//! Draw the chat screen, and run the key loop.

use crate::shell::{App, Bridge};
use ratatui::layout::{Constraint, Direction, Layout, Rect};
use ratatui::style::{Modifier, Style};
use ratatui::text::{Line as TextLine, Span};
use ratatui::widgets::{Block, Borders, Clear, List, ListItem, Paragraph, Wrap};
use ratatui::Frame;

/// Run the screen until the user quits.
pub fn run(mut app: App, bridge: Option<Bridge>) -> std::io::Result<()> {
    let mut terminal = ratatui::init();
    let result = loop {
        if let Err(e) = terminal.draw(|frame| draw(frame, &app)) {
            break Err(e);
        }
        drain_updates(&mut app, bridge.as_ref());
        if let Err(e) = wait_for_key(&mut app, bridge.as_ref()) {
            break Err(e);
        }
        if app.quit {
            break Ok(());
        }
    };
    ratatui::restore();
    result
}

/// Take every step of an answer that is ready.
fn drain_updates(app: &mut App, bridge: Option<&Bridge>) {
    let Some(bridge) = bridge else {
        return;
    };
    while let Ok(update) = bridge.updates.try_recv() {
        app.apply(update);
    }
}

fn wait_for_key(app: &mut App, bridge: Option<&Bridge>) -> std::io::Result<()> {
    use crossterm::event::{self, Event, KeyCode, KeyEventKind};
    if event::poll(std::time::Duration::from_millis(100))? {
        if let Event::Key(key) = event::read()? {
            // Windows sends a key release too; only the press counts.
            if key.kind == KeyEventKind::Release {
                return Ok(());
            }
            let sends = key.code == KeyCode::Enter && app.ready_to_send();
            app.on_key(key);
            if sends {
                app.submit(bridge);
            }
        }
    }
    Ok(())
}

pub fn draw(frame: &mut Frame, app: &App) {
    let area = frame.area();
    let rows = Layout::default()
        .direction(Direction::Vertical)
        .constraints([
            Constraint::Length(1),
            Constraint::Min(3),
            Constraint::Length(3),
            Constraint::Length(1),
        ])
        .split(area);

    draw_header(frame, app, rows[0]);

    if app.show_sidebar {
        let columns = Layout::default()
            .direction(Direction::Horizontal)
            .constraints([Constraint::Length(32), Constraint::Min(20)])
            .split(rows[1]);
        draw_sidebar(frame, app, columns[0]);
        draw_chat(frame, app, columns[1]);
    } else {
        draw_chat(frame, app, rows[1]);
    }
    draw_input(frame, app, rows[2]);
    draw_status(frame, app, rows[3]);

    if app.palette_open() {
        draw_palette(frame, app, rows[1]);
    }
}

fn draw_header(frame: &mut Frame, app: &App, area: Rect) {
    let text = format!(
        " LOOP Rust  ·  model {}  ·  {} session(s)",
        app.model,
        app.sessions.len()
    );
    let line = TextLine::from(Span::styled(
        text,
        Style::default().add_modifier(Modifier::BOLD),
    ));
    frame.render_widget(Paragraph::new(line), area);
}

fn draw_sidebar(frame: &mut Frame, app: &App, area: Rect) {
    let items: Vec<ListItem> = app
        .sessions
        .iter()
        .map(|session| {
            ListItem::new(TextLine::from(vec![
                Span::styled(format!("{:<12}", session.agent), Style::default()),
                Span::raw(session.title.clone()),
            ]))
        })
        .collect();
    let list = List::new(items)
        .block(Block::default().borders(Borders::ALL).title(" Sessions "))
        .highlight_style(Style::default().add_modifier(Modifier::REVERSED));
    let mut state = ratatui::widgets::ListState::default();
    if !app.sessions.is_empty() {
        state.select(Some(app.selected.min(app.sessions.len() - 1)));
    }
    frame.render_stateful_widget(list, area, &mut state);
}

fn draw_chat(frame: &mut Frame, app: &App, area: Rect) {
    let block = Block::default().borders(Borders::ALL).title(" Chat ");
    let inner = block.inner(area);
    let mut lines: Vec<TextLine> = Vec::new();
    for line in &app.lines {
        let who = match line.who.as_str() {
            "you" => "you> ",
            "loop" => "loop> ",
            _ => "      ",
        };
        lines.push(TextLine::from(format!("{who}{}", line.text)));
        lines.push(TextLine::from(""));
    }
    if lines.is_empty() {
        lines.push(TextLine::from(
            "This session has no turns on screen. Use `loop-rs chat` to talk to a model.",
        ));
    }
    // Show the end of the transcript.
    let height = inner.height as usize;
    let start = lines.len().saturating_sub(height.max(1));
    let shown: Vec<TextLine> = lines.into_iter().skip(start).collect();
    frame.render_widget(
        Paragraph::new(shown)
            .block(block)
            .wrap(Wrap { trim: false }),
        area,
    );
}

fn draw_input(frame: &mut Frame, app: &App, area: Rect) {
    let block = Block::default()
        .borders(Borders::ALL)
        .title(" Message  (/ for commands) ");
    let text = if app.input.is_empty() {
        TextLine::from(Span::styled(
            "Type a message, or /help for commands.",
            Style::default().add_modifier(Modifier::DIM),
        ))
    } else {
        TextLine::from(app.input.clone())
    };
    frame.render_widget(Paragraph::new(text).block(block), area);
    let x = area.x + 1 + app.input.chars().count() as u16;
    let y = area.y + 1;
    if x < area.x + area.width.saturating_sub(1) {
        frame.set_cursor_position((x, y));
    }
}

fn draw_status(frame: &mut Frame, app: &App, area: Rect) {
    let busy = if app.sending { "  ·  answering" } else { "" };
    let text = format!(
        " {}{busy}  ·  Esc clears or quits  ·  Tab completes",
        app.status
    );
    frame.render_widget(
        Paragraph::new(TextLine::from(Span::styled(
            text,
            Style::default().add_modifier(Modifier::REVERSED),
        ))),
        area,
    );
}

fn draw_palette(frame: &mut Frame, app: &App, area: Rect) {
    let hits = app.palette_hits();
    let height = (hits.len() as u16 + 2)
        .min(area.height.saturating_sub(2))
        .max(3);
    let width = 64.min(area.width.saturating_sub(4)).max(20);
    let popup = centered(area, width, height);
    frame.render_widget(Clear, popup);

    let items: Vec<ListItem> = hits
        .iter()
        .map(|command| {
            let state = match command.state {
                crate::commands::State::Ready => "",
                crate::commands::State::NotPorted => "  (later)",
            };
            ListItem::new(TextLine::from(vec![
                Span::styled(
                    format!("{:<24}", command.signature()),
                    Style::default().add_modifier(Modifier::BOLD),
                ),
                Span::raw(format!("{}{state}", command.description)),
            ]))
        })
        .collect();
    let list = List::new(items)
        .block(Block::default().borders(Borders::ALL).title(" Commands "))
        .highlight_style(Style::default().add_modifier(Modifier::REVERSED));
    let mut state = ratatui::widgets::ListState::default();
    if !hits.is_empty() {
        state.select(Some(app.palette_index.min(hits.len() - 1)));
    }
    frame.render_stateful_widget(list, popup, &mut state);
}

fn centered(area: Rect, width: u16, height: u16) -> Rect {
    let x = area.x + (area.width.saturating_sub(width)) / 2;
    let y = area.y + (area.height.saturating_sub(height)) / 2;
    Rect {
        x,
        y,
        width: width.min(area.width),
        height: height.min(area.height),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::shell::{App, SessionRow, Update};
    use ratatui::backend::TestBackend;
    use ratatui::Terminal;

    fn text_of(app: &App) -> String {
        let backend = TestBackend::new(100, 30);
        let mut terminal = Terminal::new(backend).unwrap();
        terminal.draw(|frame| draw(frame, app)).unwrap();
        let buffer = terminal.backend().buffer().clone();
        let mut out = String::new();
        for y in 0..buffer.area.height {
            for x in 0..buffer.area.width {
                out.push_str(buffer[(x, y)].symbol());
            }
            out.push('\n');
        }
        out
    }

    #[test]
    fn the_screen_shows_the_sessions_and_the_chat() {
        let app = App::new()
            .with_sessions(vec![SessionRow {
                id: "abc".into(),
                title: "fix the test".into(),
                when: "today".into(),
                agent: "coder".into(),
            }])
            .with_line("you", "hello")
            .with_line("loop", "hi there");
        let text = text_of(&app);
        assert!(text.contains("Sessions"), "{text}");
        assert!(text.contains("fix the test"), "{text}");
        assert!(text.contains("you> hello"), "{text}");
        assert!(text.contains("loop> hi there"), "{text}");
        assert!(text.contains("Message"), "{text}");
    }

    #[test]
    fn the_palette_opens_on_a_slash_and_narrows() {
        let mut app = App::new();
        for ch in "/mo".chars() {
            app.on_key(crossterm::event::KeyEvent::from(
                crossterm::event::KeyCode::Char(ch),
            ));
        }
        assert!(app.palette_open());
        let hits = app.palette_hits();
        assert!(!hits.is_empty());
        assert!(hits.iter().any(|c| c.name == "model"));
        let text = text_of(&app);
        assert!(text.contains("Commands"), "{text}");
        assert!(text.contains("/model"), "{text}");
    }

    #[test]
    fn enter_without_a_model_says_so_and_sends_nothing() {
        let mut app = App::new();
        for ch in "hello".chars() {
            app.on_key(crossterm::event::KeyEvent::from(
                crossterm::event::KeyCode::Char(ch),
            ));
        }
        assert!(!app.submit(None));
        assert!(app.lines.is_empty());
        assert!(app.status.contains("No model is connected"));
        assert!(!app.quit);
    }

    #[test]
    fn an_answer_arrives_in_steps() {
        let (command_tx, command_rx) = std::sync::mpsc::channel::<crate::shell::Command>();
        let (update_tx, update_rx) = std::sync::mpsc::channel::<Update>();
        let mut app = App::new();
        app.connect();
        for ch in "hello".chars() {
            app.on_key(crossterm::event::KeyEvent::from(
                crossterm::event::KeyCode::Char(ch),
            ));
        }
        let bridge = Bridge {
            commands: command_tx,
            updates: update_rx,
        };
        assert!(app.submit(Some(&bridge)));
        assert_eq!(
            command_rx.recv().unwrap(),
            crate::shell::Command::Prompt("hello".to_string())
        );
        assert!(app.sending);

        update_tx.send(Update::Token("hi ".into())).unwrap();
        update_tx.send(Update::Token("there".into())).unwrap();
        drain_updates(&mut app, Some(&bridge));
        assert_eq!(app.lines.last().unwrap().who, "loop");
        assert_eq!(app.lines.last().unwrap().text, "hi there");

        update_tx.send(Update::Done).unwrap();
        drain_updates(&mut app, Some(&bridge));
        assert!(!app.sending);
        assert!(app.status.contains("complete"));

        update_tx.send(Update::Failed("HTTP 401".into())).unwrap();
        drain_updates(&mut app, Some(&bridge));
        assert_eq!(app.lines.last().unwrap().who, "note");
        assert!(app.lines.last().unwrap().text.contains("401"));
    }

    #[test]
    fn escape_clears_the_palette_then_quits() {
        let mut app = App::new();
        app.on_key(crossterm::event::KeyEvent::from(
            crossterm::event::KeyCode::Char('/'),
        ));
        app.on_key(crossterm::event::KeyEvent::from(
            crossterm::event::KeyCode::Esc,
        ));
        assert!(app.input.is_empty());
        assert!(!app.quit);
        app.on_key(crossterm::event::KeyEvent::from(
            crossterm::event::KeyCode::Esc,
        ));
        assert!(app.quit);
    }
}
