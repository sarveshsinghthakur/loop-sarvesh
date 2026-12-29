//! A small line diff, used to show the user what an edit will change.

/// Show changed lines only, with one line of context.
pub fn diff_lines(old: &str, new: &str) -> String {
    if old == new {
        return "no change".into();
    }
    let before: Vec<&str> = old.lines().collect();
    let after: Vec<&str> = new.lines().collect();
    let mut out = Vec::new();
    let common = common_prefix(&before, &after);
    for line in &before[..common] {
        out.push(format!("  {line}"));
    }
    for line in &before[common..] {
        out.push(format!("- {line}"));
    }
    for line in &after[common..] {
        out.push(format!("+ {line}"));
    }
    if out.len() > 200 {
        let extra = out.len() - 200;
        out.truncate(200);
        out.push(format!("… {extra} more lines"));
    }
    out.join("\n")
}

fn common_prefix(a: &[&str], b: &[&str]) -> usize {
    let mut i = 0;
    while i < a.len() && i < b.len() && a[i] == b[i] {
        i += 1;
    }
    i
}
