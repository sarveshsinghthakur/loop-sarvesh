//! Native desktop control for `/computer run`.
//!
//! Ports the desktop part of `backend/computer/desktop.py` and the desktop
//! actions of `backend/computer/adapter.py` (`switch_window`, `focus_window`,
//! `desktop_click`, `desktop_type`, `desktop_press`, `desktop_scroll`,
//! `save_document`, `uia_invoke`, `uia_set_value`).
//!
//! Windows uses PowerShell with Win32 `user32` calls and UI Automation.
//! Linux uses `xdotool`. String arguments go to PowerShell through
//! base64-encoded environment variables to avoid quoting issues.

use std::path::PathBuf;
use std::process::Command;
use std::time::{Duration, Instant};

use base64::Engine as _;
use loop_core::LoopPaths;
use serde_json::{json, Value};

const DESKTOP_PS1: &str = r#"$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
function Dec([string]$s) {
    if ([string]::IsNullOrEmpty($s)) { return '' }
    return [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($s))
}
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public class LoopWin32 {
    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc cb, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder sb, int max);
    [DllImport("user32.dll")] public static extern int GetWindowTextLength(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int cmd);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint dx, uint dy, int data, UIntPtr extra);
    [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra);
    [StructLayout(LayoutKind.Sequential)] public struct MOUSEINPUT { public int dx; public int dy; public uint mouseData; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }
    [StructLayout(LayoutKind.Sequential)] public struct KEYBDINPUT { public ushort wVk; public ushort wScan; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }
    [StructLayout(LayoutKind.Sequential)] public struct HARDWAREINPUT { public uint uMsg; public ushort wParamL; public ushort wParamH; }
    [StructLayout(LayoutKind.Explicit)] public struct INPUTUNION { [FieldOffset(0)] public MOUSEINPUT mi; [FieldOffset(0)] public KEYBDINPUT ki; [FieldOffset(0)] public HARDWAREINPUT hi; }
    [StructLayout(LayoutKind.Sequential)] public struct INPUT { public uint type; public INPUTUNION u; }
    [DllImport("user32.dll", SetLastError = true)] public static extern uint SendInput(uint n, INPUT[] inputs, int size);
    public static string[] FindWindow(string match) {
        string[] found = null;
        string needle = match.ToLowerInvariant();
        EnumWindows(delegate(IntPtr hWnd, IntPtr lParam) {
            if (!IsWindowVisible(hWnd)) return true;
            int len = GetWindowTextLength(hWnd);
            if (len <= 0) return true;
            StringBuilder sb = new StringBuilder(len + 1);
            GetWindowText(hWnd, sb, len + 1);
            string title = sb.ToString();
            if (title.ToLowerInvariant().Contains(needle)) {
                found = new string[] { hWnd.ToInt64().ToString(), title };
                return false;
            }
            return true;
        }, IntPtr.Zero);
        return found;
    }
    public static string ActiveTitle(IntPtr hWnd) {
        int len = GetWindowTextLength(hWnd);
        if (len <= 0) return "";
        StringBuilder sb = new StringBuilder(len + 1);
        GetWindowText(hWnd, sb, len + 1);
        return sb.ToString();
    }
    public static void TypeText(string text) {
        if (string.IsNullOrEmpty(text)) return;
        List<INPUT> events = new List<INPUT>();
        foreach (char ch in text) {
            INPUT down = new INPUT();
            down.type = 1;
            down.u.ki.wVk = 0;
            down.u.ki.wScan = (ushort)ch;
            down.u.ki.dwFlags = 4;
            down.u.ki.time = 0;
            down.u.ki.dwExtraInfo = IntPtr.Zero;
            INPUT up = new INPUT();
            up.type = 1;
            up.u.ki.wVk = 0;
            up.u.ki.wScan = (ushort)ch;
            up.u.ki.dwFlags = 6;
            up.u.ki.time = 0;
            up.u.ki.dwExtraInfo = IntPtr.Zero;
            events.Add(down);
            events.Add(up);
        }
        int size = Marshal.SizeOf(typeof(INPUT));
        for (int i = 0; i < events.Count; i += 64) {
            int count = Math.Min(64, events.Count - i);
            INPUT[] chunk = new INPUT[count];
            events.CopyTo(i, chunk, 0, count);
            SendInput((uint)count, chunk, size);
        }
    }
}
'@
$mode = $env:LOOP_DESKTOP_MODE
$a = Dec $env:LOOP_DESKTOP_A
$b = Dec $env:LOOP_DESKTOP_B
try {
    switch ($mode) {
        'focus' {
            $found = [LoopWin32]::FindWindow($a)
            if (-not $found) {
                @{ ok = $false; error = "No visible window matches '$a'" } | ConvertTo-Json -Compress
                exit 0
            }
            $hwnd = [IntPtr][long]$found[0]
            $target = $hwnd.ToInt64()
            [void][LoopWin32]::ShowWindow($hwnd, 9)
            [void][LoopWin32]::SetForegroundWindow($hwnd)
            $deadline = [DateTime]::UtcNow.AddMilliseconds(500)
            while ([DateTime]::UtcNow -lt $deadline) {
                if ([LoopWin32]::GetForegroundWindow().ToInt64() -eq $target) { break }
                Start-Sleep -Milliseconds 20
            }
            @{ ok = $true; window = $found[1]; id = $found[0]; focused = ([LoopWin32]::GetForegroundWindow().ToInt64() -eq $target) } | ConvertTo-Json -Compress
        }
        'active' {
            $hwnd = [LoopWin32]::GetForegroundWindow()
            $id = $hwnd.ToInt64().ToString()
            $title = [LoopWin32]::ActiveTitle($hwnd)
            @{ ok = $true; id = $id; title = $title } | ConvertTo-Json -Compress
        }
        'click' {
            $parts = $a.Split(',')
            $x = [int]$parts[0]
            $y = [int]$parts[1]
            $flags = $b.Split(',')
            $double = ($flags[0] -eq '1')
            $button = $flags[1]
            [void][LoopWin32]::SetCursorPos($x, $y)
            Start-Sleep -Milliseconds 20
            if ($button -eq 'right') { $down = 0x0008; $up = 0x0010 } else { $down = 0x0002; $up = 0x0004 }
            [LoopWin32]::mouse_event($down, 0, 0, 0, [UIntPtr]::Zero)
            [LoopWin32]::mouse_event($up, 0, 0, 0, [UIntPtr]::Zero)
            if ($double) {
                Start-Sleep -Milliseconds 50
                [LoopWin32]::mouse_event($down, 0, 0, 0, [UIntPtr]::Zero)
                [LoopWin32]::mouse_event($up, 0, 0, 0, [UIntPtr]::Zero)
            }
            @{ ok = $true } | ConvertTo-Json -Compress
        }
        'type' {
            [LoopWin32]::TypeText($a)
            @{ ok = $true } | ConvertTo-Json -Compress
        }
        'keys' {
            $codes = @()
            if ($a.Length -gt 0) {
                foreach ($p in $a.Split(',')) { $codes += [byte][int]$p }
            }
            foreach ($c in $codes) { [LoopWin32]::keybd_event($c, 0, 0, [UIntPtr]::Zero) }
            for ($i = $codes.Count - 1; $i -ge 0; $i--) { [LoopWin32]::keybd_event($codes[$i], 0, 2, [UIntPtr]::Zero) }
            @{ ok = $true } | ConvertTo-Json -Compress
        }
        'scroll' {
            $delta = [int]$a * 120
            [LoopWin32]::mouse_event(0x0800, 0, 0, $delta, [UIntPtr]::Zero)
            @{ ok = $true } | ConvertTo-Json -Compress
        }
        default {
            [Console]::Error.WriteLine("Unknown desktop mode: $mode")
            exit 1
        }
    }
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
"#;

const UIA_PS1: &str = r#"$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
function Dec([string]$s) {
    if ([string]::IsNullOrEmpty($s)) { return '' }
    return [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($s))
}
$Mode = $env:LOOP_UIA_MODE
$Name = Dec $env:LOOP_UIA_NAME
$Value = Dec $env:LOOP_UIA_VALUE
$TimeoutMs = 4000
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::RootElement
$cond = New-Object System.Windows.Automation.OrCondition(
    (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, $Name)),
    (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::AutomationIdProperty, $Name))
)
$deadline = [DateTime]::UtcNow.AddMilliseconds($TimeoutMs)
$el = $null
while (-not $el -and [DateTime]::UtcNow -lt $deadline) {
    $el = $root.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
    if (-not $el) { Start-Sleep -Milliseconds 200 }
}
if (-not $el) { Write-Output '{"ok":false,"error":"element not found"}'; exit 0 }
$info = @{ ok = $true; name = $el.Current.Name; id = $el.Current.AutomationId; type = $el.Current.ControlType.ProgrammaticName }
if ($Mode -eq "invoke") {
    $pattern = $null
    if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
        $pattern.Invoke()
    } elseif ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) {
        $pattern.Select()
    } else {
        $info.ok = $false; $info.error = "element has no invoke or selection pattern"
    }
} elseif ($Mode -eq "set") {
    $pattern = $null
    if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$pattern)) {
        $pattern.SetValue($Value)
    } else {
        $info.ok = $false; $info.error = "element has no value pattern"
    }
}
$info | ConvertTo-Json -Compress
"#;

fn encode(value: &str) -> String {
    base64::engine::general_purpose::STANDARD.encode(value.as_bytes())
}

fn truncated(text: &str) -> String {
    text.chars().take(300).collect()
}

fn ensure_available() -> Result<(), String> {
    if cfg!(windows) {
        if crate::computer::powershell().is_some() {
            Ok(())
        } else {
            Err("PowerShell is not available.".to_string())
        }
    } else if crate::computer::find_in_path("xdotool").is_some() {
        Ok(())
    } else {
        Err("Desktop control needs Windows or xdotool on Linux. Install xdotool.".to_string())
    }
}

fn run_ps(mode: &str, a: &str, b: &str) -> Result<Value, String> {
    let ps =
        crate::computer::powershell().ok_or_else(|| "PowerShell is not available.".to_string())?;
    let script = std::env::temp_dir().join(format!("loop-desktop-{}.ps1", crate::new_hex_id()));
    std::fs::write(&script, DESKTOP_PS1).map_err(|e| format!("Desktop action failed: {e}"))?;
    let output = Command::new(ps)
        .args(["-NoProfile", "-ExecutionPolicy", "Bypass", "-File"])
        .arg(&script)
        .env("LOOP_DESKTOP_MODE", mode)
        .env("LOOP_DESKTOP_A", encode(a))
        .env("LOOP_DESKTOP_B", encode(b))
        .output();
    let _ = std::fs::remove_file(&script);
    let output = output.map_err(|e| format!("Desktop action failed: {e}"))?;
    let stdout = String::from_utf8_lossy(&output.stdout);
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        let text = if !stderr.trim().is_empty() {
            stderr.trim().to_string()
        } else {
            stdout.trim().to_string()
        };
        return Err(format!("Desktop action failed: {}", truncated(&text)));
    }
    let last = stdout
        .lines()
        .map(str::trim)
        .rfind(|line| !line.is_empty())
        .unwrap_or("");
    if last.is_empty() {
        return Err("Desktop action returned no result".to_string());
    }
    serde_json::from_str(last).map_err(|e| format!("Desktop action returned invalid JSON: {e}"))
}

fn require_ok(data: Value) -> Result<Value, String> {
    if data.get("ok").and_then(Value::as_bool).unwrap_or(false) {
        Ok(data)
    } else {
        Err(data
            .get("error")
            .and_then(Value::as_str)
            .unwrap_or("Desktop action failed")
            .to_string())
    }
}

fn run_xdotool(args: &[&str]) -> Result<String, String> {
    let output = Command::new("xdotool")
        .args(args)
        .output()
        .map_err(|e| format!("Desktop action failed: {e}"))?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!(
            "Desktop action failed: {}",
            truncated(stderr.trim())
        ));
    }
    Ok(String::from_utf8_lossy(&output.stdout).to_string())
}

/// Focus the first visible window whose title contains `match_text`.
pub fn focus_window(match_text: &str) -> Result<Value, String> {
    let match_text = match_text.trim();
    if match_text.is_empty() {
        return Err("A window title is required".to_string());
    }
    ensure_available()?;
    if cfg!(windows) {
        let data = require_ok(run_ps("focus", match_text, "")?)?;
        Ok(json!({
            "ok": true,
            "window": data.get("window").cloned().unwrap_or_else(|| json!("")),
            "id": data.get("id").cloned().unwrap_or_else(|| json!("")),
            "focused": data.get("focused").and_then(Value::as_bool).unwrap_or(false),
        }))
    } else {
        let stdout = run_xdotool(&["search", "--onlyvisible", "--name", match_text])?;
        let Some(id) = stdout.split_whitespace().next().map(str::to_string) else {
            return Err(format!("No visible window matches '{match_text}'"));
        };
        let _ = Command::new("xdotool")
            .args(["windowactivate", &id])
            .output();
        Ok(json!({"ok": true, "window": match_text, "id": id}))
    }
}

/// Return the active window id and title, or `None` when there is no window.
pub fn active_window() -> Result<Option<Value>, String> {
    ensure_available()?;
    if cfg!(windows) {
        let data = run_ps("active", "", "")?;
        let id = data.get("id").and_then(Value::as_str).unwrap_or("");
        let title = data.get("title").and_then(Value::as_str).unwrap_or("");
        Ok(Some(json!({"id": id, "title": title})))
    } else {
        let stdout = run_xdotool(&["search", "--onlyvisible", "--name", "."])?;
        let Some(id) = stdout.split_whitespace().next().map(str::to_string) else {
            return Ok(None);
        };
        let title = run_xdotool(&["getwindowname", &id])
            .map(|text| text.trim().to_string())
            .unwrap_or_default();
        Ok(Some(json!({"id": id, "title": title})))
    }
}

/// Click at screen coordinates.
pub fn click(x: i64, y: i64, double: bool, button: &str) -> Result<Value, String> {
    ensure_available()?;
    if cfg!(windows) {
        let a = format!("{x},{y}");
        let b = format!("{},{}", if double { 1 } else { 0 }, button);
        require_ok(run_ps("click", &a, &b)?)?;
    } else {
        let xs = x.to_string();
        let ys = y.to_string();
        let code = if button == "right" { "3" } else { "1" };
        let mut args = vec!["mousemove", xs.as_str(), ys.as_str(), "click"];
        if double {
            args.push("--repeat");
            args.push("2");
        }
        args.push(code);
        run_xdotool(&args)?;
    }
    Ok(json!({"ok": true, "x": x, "y": y, "double": double, "button": button}))
}

/// Type Unicode text into the active window.
pub fn type_text(text: &str) -> Result<Value, String> {
    ensure_available()?;
    if cfg!(windows) {
        require_ok(run_ps("type", text, "")?)?;
    } else {
        run_xdotool(&["type", "--clearmodifiers", "--", text])?;
    }
    Ok(json!({"ok": true, "chars": text.chars().count()}))
}

/// Press a key or key combination, such as `ctrl shift s`.
pub fn press(keys: &str) -> Result<Value, String> {
    ensure_available()?;
    let keys = (if keys.is_empty() { "Enter" } else { keys }).trim();
    if cfg!(windows) {
        let codes = key_codes(keys)?;
        let joined = codes
            .iter()
            .map(u8::to_string)
            .collect::<Vec<_>>()
            .join(",");
        require_ok(run_ps("keys", &joined, "")?)?;
    } else {
        let _ = Command::new("xdotool")
            .args(["key", "--clearmodifiers", keys])
            .output();
    }
    Ok(json!({"ok": true, "keys": keys}))
}

/// Send a mouse wheel scroll. Negative amounts scroll down.
pub fn scroll(amount: i64) -> Result<Value, String> {
    ensure_available()?;
    if cfg!(windows) {
        require_ok(run_ps("scroll", &amount.to_string(), "")?)?;
    } else {
        let button = if amount < 0 { "5" } else { "4" };
        run_xdotool(&["click", button])?;
    }
    Ok(json!({"ok": true, "amount": amount}))
}

fn uia(mode: &str, name: &str, value: &str) -> Result<Value, String> {
    if !cfg!(windows) {
        return Err("Windows UI Automation is only available on Windows".to_string());
    }
    let ps =
        crate::computer::powershell().ok_or_else(|| "PowerShell is not available.".to_string())?;
    let script = std::env::temp_dir().join(format!("loop-uia-{}.ps1", crate::new_hex_id()));
    std::fs::write(&script, UIA_PS1).map_err(|e| format!("UI Automation failed: {e}"))?;
    let output = Command::new(ps)
        .args(["-NoProfile", "-ExecutionPolicy", "Bypass", "-File"])
        .arg(&script)
        .env("LOOP_UIA_MODE", mode)
        .env("LOOP_UIA_NAME", encode(name))
        .env("LOOP_UIA_VALUE", encode(value))
        .output();
    let _ = std::fs::remove_file(&script);
    let output = output.map_err(|e| format!("UI Automation failed: {e}"))?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        let stdout = String::from_utf8_lossy(&output.stdout);
        let text = if !stderr.trim().is_empty() {
            stderr.trim().to_string()
        } else {
            stdout.trim().to_string()
        };
        return Err(format!("UI Automation failed: {}", truncated(&text)));
    }
    let stdout = String::from_utf8_lossy(&output.stdout);
    let lines: Vec<&str> = stdout
        .lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .collect();
    let Some(last) = lines.last() else {
        return Err("UI Automation returned no result".to_string());
    };
    let data: Value = serde_json::from_str(last)
        .map_err(|e| format!("UI Automation returned invalid JSON: {e}"))?;
    if !data.get("ok").and_then(Value::as_bool).unwrap_or(false) {
        let error = data
            .get("error")
            .and_then(Value::as_str)
            .unwrap_or("element not found");
        return Err(format!("UI Automation: {error}"));
    }
    Ok(data)
}

/// Find a UI Automation element by name or id and invoke it.
pub fn uia_invoke(name: &str) -> Result<Value, String> {
    uia("invoke", name, "")
}

/// Find a UI Automation element and set its value.
pub fn uia_set_value(name: &str, value: &str) -> Result<Value, String> {
    uia("set", name, value)
}

/// Save the active application document through its Save As dialog.
pub fn save_document(target: &str) -> Result<Value, String> {
    let trimmed = target.trim().trim_matches('"');
    let mut path = PathBuf::from(trimmed);
    if !path.is_absolute() {
        path = LoopPaths::discover().root.join("reports").join(path);
    }
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)
            .map_err(|e| format!("Could not create the save folder: {e}"))?;
    }
    let before = active_window()?
        .and_then(|value| value.get("id").and_then(Value::as_str).map(str::to_string));
    press("ctrl shift s")?;
    let deadline = Instant::now() + Duration::from_millis(1200);
    while Instant::now() < deadline {
        if let Some(current) = active_window()? {
            let current_id = current.get("id").and_then(Value::as_str).unwrap_or("");
            let title = current
                .get("title")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_ascii_lowercase();
            if Some(current_id) != before.as_deref() || title.contains("save") {
                break;
            }
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    if crate::computer::list_windows_raw()?.is_empty() {
        return Err("No active window for saving".to_string());
    }
    type_text(&path.to_string_lossy())?;
    press("enter")?;
    let deadline = Instant::now() + Duration::from_secs(5);
    while Instant::now() < deadline {
        if path.is_file() {
            break;
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    if !path.is_file() {
        return Ok(json!({
            "path": path.to_string_lossy(),
            "verified": false,
            "message": "The Save As dialog did not create the file. Save it manually.",
        }));
    }
    Ok(json!({
        "path": path.to_string_lossy(),
        "verified": true,
        "verification": "file exists",
    }))
}

/// Parse coordinates from `target` or `value`.
pub fn parse_xy(target: &str, value: &str) -> Result<(i64, i64), String> {
    let raw = if target.is_empty() { value } else { target };
    let nums: Vec<i64> = raw
        .replace(',', " ")
        .split_whitespace()
        .filter_map(number_token)
        .collect();
    if nums.len() < 2 {
        return Err("desktop_click needs x and y coordinates (e.g. target='420, 300')".to_string());
    }
    Ok((nums[0], nums[1]))
}

fn number_token(token: &str) -> Option<i64> {
    let body = token.strip_prefix('-').unwrap_or(token);
    if body.is_empty() {
        return None;
    }
    let mut parts = body.split('.');
    let whole = parts.next().unwrap_or("");
    let frac = parts.next();
    if parts.next().is_some() {
        return None;
    }
    if whole.is_empty() || !whole.chars().all(|c| c.is_ascii_digit()) {
        return None;
    }
    if let Some(frac) = frac {
        if frac.is_empty() || !frac.chars().all(|c| c.is_ascii_digit()) {
            return None;
        }
    }
    let value: f64 = token.parse().ok()?;
    Some(value.trunc() as i64)
}

/// Parse a scroll amount, defaulting to 3 when empty.
pub fn parse_scroll_amount(value: &str) -> Result<i64, String> {
    if value.is_empty() {
        return Ok(3);
    }
    let parsed: f64 = value
        .trim()
        .parse()
        .map_err(|_| format!("Invalid scroll amount: '{value}'"))?;
    Ok(parsed.trunc() as i64)
}

fn key_codes(keys: &str) -> Result<Vec<u8>, String> {
    let keys = keys.trim();
    let mut parts: Vec<String> = keys
        .replace('+', " ")
        .split_whitespace()
        .map(str::to_lowercase)
        .collect();
    if parts.is_empty() {
        parts.push("enter".to_string());
    }
    let codes: Vec<u8> = parts.iter().filter_map(|p| virtual_key(p)).collect();
    if codes.is_empty() {
        return Err(format!("Unsupported key specification: '{keys}'"));
    }
    Ok(codes)
}

fn virtual_key(part: &str) -> Option<u8> {
    let code: u8 = match part {
        "enter" | "return" => 0x0D,
        "tab" => 0x09,
        "escape" | "esc" => 0x1B,
        "space" => 0x20,
        "backspace" => 0x08,
        "delete" => 0x2E,
        "insert" => 0x2D,
        "home" => 0x24,
        "end" => 0x23,
        "pgup" | "pageup" => 0x21,
        "pgdn" | "pagedown" => 0x22,
        "up" => 0x26,
        "down" => 0x28,
        "left" => 0x25,
        "right" => 0x27,
        "ctrl" | "control" => 0x11,
        "shift" => 0x10,
        "alt" => 0x12,
        "win" => 0x5B,
        "f1" => 0x70,
        "f2" => 0x71,
        "f3" => 0x72,
        "f4" => 0x73,
        "f5" => 0x74,
        "f6" => 0x75,
        "f7" => 0x76,
        "f8" => 0x77,
        "f9" => 0x78,
        "f10" => 0x79,
        "f11" => 0x7A,
        "f12" => 0x7B,
        "a" => 0x41,
        "c" => 0x43,
        "s" => 0x53,
        "v" => 0x56,
        "x" => 0x58,
        "f" => 0x46,
        "o" => 0x4F,
        "p" => 0x50,
        "n" => 0x4E,
        "t" => 0x54,
        "w" => 0x57,
        _ => 0,
    };
    if code != 0 {
        return Some(code);
    }
    let mut chars = part.chars();
    if let (Some(ch), None) = (chars.next(), chars.next()) {
        if ch.is_alphanumeric() {
            let upper = ch.to_ascii_uppercase();
            if upper.is_ascii() {
                return Some(upper as u8);
            }
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn maps_keys_like_python() {
        assert_eq!(key_codes("ctrl shift s").unwrap(), vec![0x11, 0x10, 0x53]);
        assert_eq!(key_codes("ctrl+shift+s").unwrap(), vec![0x11, 0x10, 0x53]);
        assert_eq!(key_codes("enter").unwrap(), vec![0x0D]);
        assert_eq!(key_codes("").unwrap(), vec![0x0D]);
        assert_eq!(key_codes(" ").unwrap(), vec![0x0D]);
        assert_eq!(key_codes("5").unwrap(), vec![0x35]);
        assert_eq!(key_codes("pgdn f4").unwrap(), vec![0x22, 0x73]);
        assert_eq!(
            key_codes("nope").unwrap_err(),
            "Unsupported key specification: 'nope'"
        );
    }

    #[test]
    fn parses_click_coordinates() {
        assert_eq!(parse_xy("420, 300", "").unwrap(), (420, 300));
        assert_eq!(parse_xy("", "10 20").unwrap(), (10, 20));
        assert_eq!(parse_xy("x 10.9 y 20.2", "").unwrap(), (10, 20));
        assert!(parse_xy("x=10.9 y=20.2", "").is_err());
        assert_eq!(parse_xy("-5, 7", "").unwrap(), (-5, 7));
        assert_eq!(
            parse_xy("100", "").unwrap_err(),
            "desktop_click needs x and y coordinates (e.g. target='420, 300')"
        );
    }

    #[test]
    fn parses_scroll_amounts() {
        assert_eq!(parse_scroll_amount("").unwrap(), 3);
        assert_eq!(parse_scroll_amount("5").unwrap(), 5);
        assert_eq!(parse_scroll_amount("-2.7").unwrap(), -2);
        assert_eq!(parse_scroll_amount("-5").unwrap(), -5);
        assert!(parse_scroll_amount("abc").is_err());
    }

    #[test]
    #[ignore = "touches the real desktop session"]
    fn live_desktop_smoke() {
        let active = active_window().expect("active window query");
        assert!(active.is_some());
        let missing = focus_window("loop-nonexistent-window-title-xyz");
        assert!(missing.is_err());
    }
}
