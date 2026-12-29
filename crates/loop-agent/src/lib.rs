//! The LOOP work loop: answer, then check the answer, until it is really done.
//!
//! This is the Rust version of the re-checking loop in
//! `backend/agents/graph_agent.py`. One worker model does the task. One judge
//! model reads the conversation and answers `DONE` or `CONTINUE: <what is
//! left>`. A round that is not done goes back to the worker with the note.

use loop_core::{LoopError, Result, VerificationStatus};
use loop_providers::{ChatMessage, ChatRequest, Client, Usage};

pub const VERIFIER_PROMPT: &str = "You are the completion checker for LOOP, an autonomous coding agent working inside a workspace.
Decide whether the agent has actually finished the user's request, judging from the conversation and tool steps.
Rules:
- Answer DONE only if the requested result exists and was verified (files written, command succeeded, answer given).
- If the agent only promised to do something, skipped a step, or something failed and was not fixed, answer CONTINUE with one short sentence saying what remains.
- Never invent new requirements.
Reply with exactly one line: \"DONE\" or \"CONTINUE: <what remains>\".";

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Verdict {
    Done,
    Continue(String),
}

/// Read the judge answer. A judge that does not say DONE is not done.
pub fn parse_verdict(text: &str) -> Verdict {
    let line = text
        .lines()
        .map(str::trim)
        .find(|l| !l.is_empty())
        .unwrap_or("");
    let upper = line.to_ascii_uppercase();
    if upper == "DONE" || upper.starts_with("DONE.") || upper.starts_with("DONE ") {
        return Verdict::Done;
    }
    if let Some(rest) = upper.strip_prefix("CONTINUE") {
        let note = line
            .char_indices()
            .nth("CONTINUE".len())
            .map(|(i, _)| &line[i..])
            .unwrap_or("");
        let note = note.trim_start_matches([':', '-', ' ']).trim();
        let note = if note.is_empty() {
            rest.trim_start_matches([':', '-', ' ']).trim().to_string()
        } else {
            note.to_string()
        };
        return Verdict::Continue(note);
    }
    Verdict::Continue(line.to_string())
}

#[derive(Debug, Clone)]
pub struct Round {
    pub number: u32,
    pub answer: String,
    pub verdict: Verdict,
    pub usage: Usage,
}

#[derive(Debug, Clone)]
pub struct Report {
    pub status: VerificationStatus,
    pub rounds: u32,
    pub answer: String,
    pub remaining: Option<String>,
    pub log: Vec<Round>,
}

impl Report {
    pub fn is_done(&self) -> bool {
        self.status == VerificationStatus::Passed
    }
}

#[derive(Debug, Clone)]
pub struct Config {
    pub max_rounds: u32,
    pub worker_model: Option<String>,
    pub judge_model: Option<String>,
    pub system_prompt: String,
}

impl Default for Config {
    fn default() -> Self {
        Self {
            max_rounds: 4,
            worker_model: None,
            judge_model: None,
            system_prompt:
                "You are LOOP, a careful coding agent. Do the task, then say what you did.".into(),
        }
    }
}

pub struct Engine {
    worker: Client,
    judge: Client,
    config: Config,
}

impl Engine {
    /// The judge can be a second client on the same provider, or another
    /// provider. Both must be ready to make calls.
    pub fn new(worker: Client, judge: Client, config: Config) -> Self {
        Self {
            worker,
            judge,
            config,
        }
    }

    pub fn config(&self) -> &Config {
        &self.config
    }

    /// Run the task, then re-check it, until the judge says DONE.
    pub async fn run(
        &self,
        task: &str,
        mut on_token: impl FnMut(&str),
        mut on_round: impl FnMut(&Round),
    ) -> Result<Report> {
        if task.trim().is_empty() {
            return Err(LoopError::Invalid("task is empty".into()));
        }

        let worker_model = self
            .worker
            .config()
            .model_or(self.config.worker_model.as_deref());
        let judge_model = self.judge.config().model_or(
            self.config
                .judge_model
                .as_deref()
                .or(self.config.worker_model.as_deref()),
        );
        if worker_model.is_empty() {
            return Err(LoopError::Invalid(
                "no model for the worker: set default_model or --model".into(),
            ));
        }
        if judge_model.is_empty() {
            return Err(LoopError::Invalid(
                "no model for the judge: set default_model or --model".into(),
            ));
        }

        let mut messages = vec![
            ChatMessage::system(self.config.system_prompt.clone()),
            ChatMessage::user(task.to_string()),
        ];
        let mut log = Vec::new();
        let mut last_answer = String::new();

        for number in 1..=self.config.max_rounds {
            let mut request = ChatRequest::new(worker_model.clone(), messages.clone());
            request.temperature = self.worker.config().temperature;
            request.max_tokens = self.worker.config().max_tokens;
            let answer = self.worker.chat_stream(&request, &mut on_token).await?;
            last_answer = answer.text.clone();
            messages.push(ChatMessage::new(
                loop_core::Role::Assistant,
                answer.text.clone(),
            ));

            let mut check = ChatRequest::new(judge_model.clone(), {
                let mut list = messages.clone();
                list.push(ChatMessage::system(VERIFIER_PROMPT));
                list
            });
            check.temperature = 0.0;
            check.max_tokens = 200;
            let judged = self.judge.chat(&check).await?;
            let verdict = parse_verdict(&judged.text);

            let round = Round {
                number,
                answer: answer.text.clone(),
                verdict: verdict.clone(),
                usage: answer.usage.clone(),
            };
            on_round(&round);
            log.push(round);

            match verdict {
                Verdict::Done => {
                    return Ok(Report {
                        status: VerificationStatus::Passed,
                        rounds: number,
                        answer: last_answer,
                        remaining: None,
                        log,
                    });
                }
                Verdict::Continue(note) => {
                    messages.push(ChatMessage::user(format!(
                        "Continue. This is still open: {note}"
                    )));
                    if number == self.config.max_rounds {
                        return Ok(Report {
                            status: VerificationStatus::BudgetExhausted,
                            rounds: number,
                            answer: last_answer,
                            remaining: Some(note),
                            log,
                        });
                    }
                }
            }
        }

        Ok(Report {
            status: VerificationStatus::BudgetExhausted,
            rounds: self.config.max_rounds,
            answer: last_answer,
            remaining: None,
            log,
        })
    }
}

/// A simple multi-turn chat that keeps its history.
pub struct Chat {
    client: Client,
    model: Option<String>,
    messages: Vec<ChatMessage>,
}

impl Chat {
    pub fn new(client: Client, model: Option<String>, system_prompt: impl Into<String>) -> Self {
        Self {
            client,
            model,
            messages: vec![ChatMessage::system(system_prompt)],
        }
    }

    pub fn history(&self) -> &[ChatMessage] {
        &self.messages
    }

    pub fn seed(&mut self, role: loop_core::Role, content: impl Into<String>) {
        self.messages.push(ChatMessage::new(role, content));
    }

    pub async fn send(&mut self, prompt: &str, mut on_token: impl FnMut(&str)) -> Result<String> {
        let model = self.client.config().model_or(self.model.as_deref());
        self.messages.push(ChatMessage::user(prompt));
        let mut request = ChatRequest::new(model, self.messages.clone());
        request.temperature = self.client.config().temperature;
        request.max_tokens = self.client.config().max_tokens;
        let answer = self.client.chat_stream(&request, &mut on_token).await;
        match answer {
            Ok(result) => {
                self.messages.push(ChatMessage::new(
                    loop_core::Role::Assistant,
                    result.text.clone(),
                ));
                Ok(result.text)
            }
            Err(e) => {
                self.messages.pop();
                Err(e)
            }
        }
    }
}

#[cfg(test)]
mod tests;
