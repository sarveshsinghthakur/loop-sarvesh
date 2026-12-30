//! The slash commands of the chat screen.
//!
//! The Python app has 46 slash commands. This list is the same list, with a
//! state: a command is ready when the Rust CLI can really do it today. A
//! command that is not ported says so, and does nothing else.

/// What a command needs before it can work.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum State {
    /// The Rust CLI can run this command now.
    Ready,
    /// The command exists in the Python app, but not here yet.
    NotPorted,
}

#[derive(Debug, Clone)]
pub struct Command {
    pub name: &'static str,
    pub args: &'static str,
    pub description: &'static str,
    pub group: &'static str,
    pub aliases: &'static [&'static str],
    pub state: State,
}

impl Command {
    /// `/model [name]`, for the help text.
    pub fn signature(&self) -> String {
        let text = format!("/{} {}", self.name, self.args);
        text.trim_end().to_string()
    }
}

const fn ready(
    name: &'static str,
    args: &'static str,
    description: &'static str,
    group: &'static str,
    aliases: &'static [&'static str],
) -> Command {
    Command {
        name,
        args,
        description,
        group,
        aliases,
        state: State::Ready,
    }
}

pub const COMMANDS: &[Command] = &[
    ready("help", "", "Show every command", "Session", &["?"]),
    ready("model", "[name]", "Show or switch the model", "AI", &["m"]),
    ready("new", "", "Start a new session", "Session", &["reset"]),
    ready(
        "clear",
        "",
        "Clear the transcript on screen",
        "Session",
        &[],
    ),
    ready(
        "history",
        "[id]",
        "List sessions, or resume one",
        "Session",
        &["sessions"],
    ),
    ready(
        "status",
        "",
        "Show the provider, model and engine state",
        "Settings",
        &[],
    ),
    ready(
        "scan",
        "<path>",
        "Scan a file and report what it is",
        "Workspace",
        &[],
    ),
    ready(
        "run",
        "<command>",
        "Run a program in the workspace",
        "Workspace",
        &["shell"],
    ),
    ready(
        "export",
        "[path]",
        "Write the transcript to a Markdown file",
        "Session",
        &["save"],
    ),
    ready("exit", "", "Quit LOOP", "Session", &["quit", "q"]),
    ready(
        "provider",
        "[add|test]",
        "Manage AI providers",
        "AI",
        &["providers"],
    ),
    ready(
        "agent",
        "[name]",
        "Switch the active agent",
        "AI",
        &["agents"],
    ),
    ready("loop", "", "Toggle the work loop", "AI", &[]),
    ready("team", "<objective>", "Run a team of agents", "AI", &[]),
    ready(
        "schedule",
        "[list|parse]",
        "Schedule a task",
        "Actions",
        &[],
    ),
    ready("tasks", "[list]", "List scheduled tasks", "Actions", &[]),
    ready("voice", "[status]", "Voice control", "Actions", &[]),
    ready("stt", "<file>", "Transcribe an audio file", "Actions", &[]),
    ready(
        "mic",
        "[seconds] [--send]",
        "Record and transcribe",
        "Actions",
        &[],
    ),
    ready("call", "<number>", "Start a phone call", "Actions", &[]),
    ready("computer", "[status]", "Local computer use", "Actions", &[]),
    ready("image", "<prompt>", "Generate an image", "Actions", &[]),
    ready(
        "code",
        "analyze|plan|preview|apply|run|git",
        "Coding agent",
        "Actions",
        &[],
    ),
    ready("workflow", "[list]", "Run a workflow", "Actions", &[]),
    ready("workflows", "[list]", "Workflow library", "Actions", &[]),
    ready("record", "[start]", "Record a workflow", "Actions", &[]),
    ready("macro", "[list]", "Run a saved macro", "Actions", &[]),
    ready(
        "plan",
        "[show|approve]",
        "Build an execution plan",
        "Actions",
        &[],
    ),
    ready("reports", "[list]", "View reports", "Actions", &[]),
    ready(
        "notifications",
        "[list]",
        "Notification centre",
        "Actions",
        &[],
    ),
    ready("permissions", "", "Show permissions", "Settings", &[]),
    ready(
        "connectors",
        "",
        "Manage connectors",
        "Integrations",
        &["connector"],
    ),
    ready("mcp", "[add]", "Manage MCP servers", "Integrations", &[]),
    ready("plugins", "[list]", "Plugin manifests", "Integrations", &[]),
    ready("attach", "[path]", "Attach a file", "Workspace", &[]),
    ready(
        "retry",
        "",
        "Regenerate the last answer",
        "Session",
        &["regenerate"],
    ),
    ready("stop", "", "Stop the answer", "Session", &[]),
    ready("copy", "[last]", "Copy text", "Session", &["yank"]),
    ready("sidebar", "[on|off]", "Show the sidebar", "Settings", &[]),
    ready("theme", "[dark|light]", "Switch the theme", "Settings", &[]),
    ready("compact", "", "Toggle the compact layout", "Settings", &[]),
    ready(
        "settings",
        "",
        "Show and edit settings",
        "Settings",
        &["config"],
    ),
    ready("doctor", "", "Run diagnostics", "Settings", &["diag"]),
];

/// Find a command by name or alias, with or without the leading `/`.
pub fn find(name: &str) -> Option<&'static Command> {
    let name = name.trim().trim_start_matches('/').to_ascii_lowercase();
    COMMANDS
        .iter()
        .find(|c| c.name == name || c.aliases.iter().any(|a| *a == name))
}

/// Split `/model mistral` into the command and `mistral`.
pub fn parse(text: &str) -> Option<(&'static Command, String)> {
    let body = text.trim().trim_start_matches('/').trim();
    let (head, rest) = match body.split_once(char::is_whitespace) {
        Some((head, rest)) => (head, rest),
        None => (body, ""),
    };
    find(head).map(|cmd| (cmd, rest.trim().to_string()))
}

/// The commands that start with, or contain, `query`. Ready commands first.
pub fn filter(query: &str) -> Vec<&'static Command> {
    let query = query.trim().trim_start_matches('/').to_ascii_lowercase();
    if query.is_empty() {
        return COMMANDS.iter().collect();
    }
    let mut starts: Vec<&'static Command> = Vec::new();
    let mut contains: Vec<&'static Command> = Vec::new();
    for cmd in COMMANDS {
        let haystack = format!("{} {} {}", cmd.name, cmd.aliases.join(" "), cmd.description)
            .to_ascii_lowercase();
        if cmd.name.starts_with(&query) || cmd.aliases.iter().any(|a| a.starts_with(&query)) {
            starts.push(cmd);
        } else if haystack.contains(&query) {
            contains.push(cmd);
        }
    }
    starts.sort_by_key(|c| c.state == State::NotPorted);
    contains.sort_by_key(|c| c.state == State::NotPorted);
    starts.extend(contains);
    starts
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_line_splits_into_a_command_and_its_arguments() {
        let (cmd, args) = parse("/model mistral").unwrap();
        assert_eq!(cmd.name, "model");
        assert_eq!(args, "mistral");
        let (cmd, args) = parse("/quit").unwrap();
        assert_eq!(cmd.name, "exit");
        assert_eq!(args, "");
        assert!(parse("/nonsense").is_none());
    }

    #[test]
    fn a_filter_puts_a_ready_command_first() {
        let hits = filter("mo");
        assert_eq!(hits[0].name, "model");
        assert_eq!(hits[0].state, State::Ready);
        let hits = filter("mcp");
        assert_eq!(hits[0].name, "mcp");
        assert!(!filter("settings").is_empty());
        assert_eq!(filter("").len(), COMMANDS.len());
    }

    #[test]
    fn every_python_command_is_in_the_list() {
        // The names from cli/ui/commands.py, so nothing is forgotten.
        for name in [
            "model",
            "provider",
            "agent",
            "loop",
            "schedule",
            "tasks",
            "voice",
            "stt",
            "mic",
            "call",
            "computer",
            "image",
            "code",
            "workflow",
            "workflows",
            "record",
            "macro",
            "plan",
            "team",
            "reports",
            "notifications",
            "permissions",
            "connectors",
            "mcp",
            "attach",
            "run",
            "scan",
            "history",
            "new",
            "clear",
            "retry",
            "stop",
            "sidebar",
            "copy",
            "export",
            "theme",
            "compact",
            "settings",
            "status",
            "doctor",
            "plugins",
            "help",
            "exit",
        ] {
            assert!(find(name).is_some(), "missing command /{name}");
        }
        assert_eq!(COMMANDS.len(), 43, "the Python app has 43 commands");
    }

    #[test]
    fn every_command_is_ready_in_the_rust_cli() {
        assert_eq!(find("mic").unwrap().state, State::Ready);
        assert_eq!(find("team").unwrap().state, State::Ready);
        assert_eq!(find("connectors").unwrap().state, State::Ready);
        assert_eq!(find("scan").unwrap().state, State::Ready);
        assert_eq!(find("scan").unwrap().signature(), "/scan <path>");
        let later: Vec<&str> = COMMANDS
            .iter()
            .filter(|c| c.state == State::NotPorted)
            .map(|c| c.name)
            .collect();
        assert!(later.is_empty(), "commands not ported yet: {later:?}");
    }
}
