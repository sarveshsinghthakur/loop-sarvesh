//! The LOOP work loop: answer, then check the answer, until it is really done.
//!
//! This is the Rust version of the re-checking loop in
//! `backend/agents/graph_agent.py`. One worker model does the task. One judge
//! model reads the conversation and answers `DONE` or `CONTINUE: <what is
//! left>`. A round that is not done goes back to the worker with the note.

use loop_core::{LoopError, Result, VerificationStatus};
use loop_providers::{ChatMessage, ChatRequest, Client, ToolDefinition, Usage};
use std::sync::Arc;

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
    /// The tools the worker ran in this round, in order.
    pub tools: Vec<String>,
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
    tools: Option<Arc<loop_tools::Tools>>,
    step_limit: u32,
}

impl Engine {
    /// The judge can be a second client on the same provider, or another
    /// provider. Both must be ready to make calls.
    pub fn new(worker: Client, judge: Client, config: Config) -> Self {
        Self {
            worker,
            judge,
            config,
            tools: None,
            step_limit: 8,
        }
    }

    /// Let the worker call tools. Approval is enforced by the tool policy.
    pub fn with_tools(mut self, tools: loop_tools::Tools) -> Self {
        self.tools = Some(Arc::new(tools));
        self
    }

    /// Cap the tool calls in one round. The default is 8.
    pub fn with_step_limit(mut self, steps: u32) -> Self {
        self.step_limit = steps.max(1);
        self
    }

    pub fn config(&self) -> &Config {
        &self.config
    }

    /// Run the task, then re-check it, until the judge says DONE.
    pub async fn run(
        &self,
        task: &str,
        on_token: impl FnMut(&str),
        on_round: impl FnMut(&Round),
    ) -> Result<Report> {
        self.run_with_tools(task, on_token, on_round, |_, _| {})
            .await
    }

    /// The same loop, and it reports each tool result as it happens.
    pub async fn run_with_tools(
        &self,
        task: &str,
        mut on_token: impl FnMut(&str),
        mut on_round: impl FnMut(&Round),
        mut on_tool: impl FnMut(&str, &loop_tools::ToolResult),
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

        let tool_definitions: Vec<ToolDefinition> = if self.tools.is_some() {
            loop_tools::TOOLS
                .iter()
                .map(|spec| ToolDefinition {
                    name: spec.id.to_string(),
                    description: spec.description.to_string(),
                    parameters: spec.parameters(),
                })
                .collect()
        } else {
            Vec::new()
        };

        for number in 1..=self.config.max_rounds {
            let mut request = ChatRequest::new(worker_model.clone(), messages.clone());
            request.temperature = self.worker.config().temperature;
            request.max_tokens = self.worker.config().max_tokens;
            request.tools = tool_definitions.clone();
            let mut answer = self.worker.chat_stream(&request, &mut on_token).await?;
            let mut used: Vec<String> = Vec::new();
            let mut steps = 0;

            // The worker may ask for tools. Run them and let it read the
            // results, in the same round.
            while !answer.tool_calls.is_empty() {
                if steps >= self.step_limit {
                    break;
                }
                steps += 1;
                messages.push(ChatMessage::assistant_with_tools(
                    answer.text.clone(),
                    answer.tool_calls.clone(),
                ));
                for call in &answer.tool_calls {
                    used.push(call.name.clone());
                    let args: serde_json::Value = serde_json::from_str(&call.arguments)
                        .unwrap_or_else(|_| serde_json::json!({}));
                    let text = match &self.tools {
                        Some(tools) => match tools.invoke(&call.name, &args).await {
                            Ok(result) => {
                                on_tool(&call.name, &result);
                                tool_text(&result)
                            }
                            Err(e) => format!("error: {e}"),
                        },
                        None => "error: no tool is available in this run".to_string(),
                    };
                    messages.push(ChatMessage::tool_result(
                        call.id.clone(),
                        call.name.clone(),
                        text,
                    ));
                }
                if steps >= self.step_limit {
                    break;
                }
                let mut again = ChatRequest::new(worker_model.clone(), messages.clone());
                again.temperature = self.worker.config().temperature;
                again.max_tokens = self.worker.config().max_tokens;
                again.tools = tool_definitions.clone();
                answer = self.worker.chat_stream(&again, &mut on_token).await?;
            }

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
                tools: used,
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

/// The tool result as text that the model can read.
fn tool_text(result: &loop_tools::ToolResult) -> String {
    let mut text = result.summary.clone();
    if !result.output.is_empty() {
        text.push('\n');
        text.push_str(&result.output);
    }
    if result.truncated {
        text.push_str("\n(the output was cut)");
    }
    // Keep the context small. A tool can print a lot.
    const LIMIT: usize = 16_000;
    if text.chars().count() > LIMIT {
        text = text.chars().take(LIMIT).collect();
        text.push_str("\n(the output was cut for the model)");
    }
    text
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

    /// The model this chat asks for, when one was given.
    pub fn model(&self) -> Option<&str> {
        self.model.as_deref()
    }

    /// Use another model for the next turns.
    pub fn set_model(&mut self, model: impl Into<String>) {
        let model = model.into();
        self.model = if model.trim().is_empty() {
            None
        } else {
            Some(model)
        };
    }

    /// Drop the turns, and keep the system prompt.
    pub fn clear_history(&mut self) {
        self.messages.retain(|m| m.role == loop_core::Role::System);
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
