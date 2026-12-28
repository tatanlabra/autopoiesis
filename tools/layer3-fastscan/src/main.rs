//! Zero-dependency parallel literal scanner & RFC 8259 JSONL turn extractor for Penta Agent Layer 3.
//! Mirrors `session_recall_layer3.parse_session_turns()` 1-to-1 in parallel Rust across Claude Code,
//! Codex CLI, and Gemini/Antigravity session corpora, emitting only matching full turns to Python
//! so Python applies exact full-turn regex redaction BEFORE snippet slicing (`safe_text`).

use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::thread;
use std::time::UNIX_EPOCH;

// --------------------------------------------------------------------------- Minimal RFC 8259 JSON

#[derive(Clone, Debug)]
enum JVal {
    Null,
    Bool(bool),
    Num(String),
    Str(String),
    Arr(Vec<JVal>),
    Obj(Vec<(String, JVal)>),
}

impl JVal {
    fn as_obj(&self) -> Option<&[(String, JVal)]> {
        match self {
            JVal::Obj(v) => Some(v),
            _ => None,
        }
    }
    fn get(&self, key: &str) -> Option<&JVal> {
        let pairs = self.as_obj()?;
        // Python json.loads keeps the LAST occurrence if duplicate keys exist.
        for (k, v) in pairs.iter().rev() {
            if k == key {
                return Some(v);
            }
        }
        None
    }
    fn is_truthy(&self) -> bool {
        match self {
            JVal::Null => false,
            JVal::Bool(b) => *b,
            JVal::Num(s) => s != "0" && s != "0.0" && s != "-0",
            JVal::Str(s) => !s.is_empty(),
            JVal::Arr(a) => !a.is_empty(),
            JVal::Obj(o) => !o.is_empty(),
        }
    }
    fn to_py_str(&self) -> String {
        match self {
            JVal::Null => "None".to_string(),
            JVal::Bool(true) => "True".to_string(),
            JVal::Bool(false) => "False".to_string(),
            JVal::Num(n) => n.clone(),
            JVal::Str(s) => s.clone(),
            JVal::Arr(_) | JVal::Obj(_) => self.to_py_json(),
        }
    }
    fn to_py_json(&self) -> String {
        let mut out = String::new();
        self.write_py_json(&mut out);
        out
    }
    fn write_py_json(&self, out: &mut String) {
        match self {
            JVal::Null => out.push_str("null"),
            JVal::Bool(true) => out.push_str("true"),
            JVal::Bool(false) => out.push_str("false"),
            JVal::Num(n) => out.push_str(n),
            JVal::Str(s) => {
                out.push('"');
                push_json_escaped(out, s);
                out.push('"');
            }
            JVal::Arr(a) => {
                out.push('[');
                for (i, item) in a.iter().enumerate() {
                    if i > 0 {
                        out.push_str(", ");
                    }
                    item.write_py_json(out);
                }
                out.push(']');
            }
            JVal::Obj(o) => {
                out.push('{');
                for (i, (k, v)) in o.iter().enumerate() {
                    if i > 0 {
                        out.push_str(", ");
                    }
                    out.push('"');
                    push_json_escaped(out, k);
                    out.push_str("\": ");
                    v.write_py_json(out);
                }
                out.push('}');
            }
        }
    }
}

fn push_json_escaped(out: &mut String, s: &str) {
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\x08' => out.push_str("\\b"),
            '\x0c' => out.push_str("\\f"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
}

fn json_escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 8);
    push_json_escaped(&mut out, s);
    out
}

struct JsonParser<'a> {
    b: &'a [u8],
    i: usize,
    elide_long: bool,
}

impl<'a> JsonParser<'a> {
    fn new(s: &'a str, elide_long: bool) -> Self {
        Self { b: s.as_bytes(), i: 0, elide_long }
    }
    fn skip_ws(&mut self) {
        while self.i < self.b.len() && matches!(self.b[self.i], b' ' | b'\t' | b'\r' | b'\n') {
            self.i += 1;
        }
    }
    fn parse_val(&mut self, depth: usize) -> Option<JVal> {
        if depth > 128 {
            return None;
        }
        self.skip_ws();
        let &ch = self.b.get(self.i)?;
        match ch {
            b'"' => self.parse_str(false).map(JVal::Str),
            b'{' => self.parse_obj(depth + 1),
            b'[' => self.parse_arr(depth + 1),
            b't' => {
                if self.b.get(self.i..self.i + 4) == Some(b"true") {
                    self.i += 4;
                    Some(JVal::Bool(true))
                } else {
                    None
                }
            }
            b'f' => {
                if self.b.get(self.i..self.i + 5) == Some(b"false") {
                    self.i += 5;
                    Some(JVal::Bool(false))
                } else {
                    None
                }
            }
            b'n' => {
                if self.b.get(self.i..self.i + 4) == Some(b"null") {
                    self.i += 4;
                    Some(JVal::Null)
                } else {
                    None
                }
            }
            b'-' | b'0'..=b'9' => self.parse_num(),
            _ => None,
        }
    }
    fn parse_hex4(&mut self) -> Option<u16> {
        let slice = self.b.get(self.i..self.i + 4)?;
        let s = std::str::from_utf8(slice).ok()?;
        let v = u16::from_str_radix(s, 16).ok()?;
        self.i += 4;
        Some(v)
    }
    fn parse_str(&mut self, is_key: bool) -> Option<String> {
        if *self.b.get(self.i)? != b'"' {
            return None;
        }
        self.i += 1;
        let start = self.i;
        // Zero-allocation fast path for long value strings on non-matching lines (only need non-empty bool for seq).
        if self.elide_long && !is_key {
            let mut non_ws = false;
            let mut has_esc = false;
            while self.i < self.b.len() {
                let b = self.b[self.i];
                if b == b'"' {
                    let len = self.i - start;
                    let end = self.i;
                    self.i += 1;
                    if len <= 64 && !has_esc {
                        return Some(std::str::from_utf8(&self.b[start..end]).ok()?.to_string());
                    }
                    if len <= 64 {
                        // Fall back to exact decode for short strings (e.g. "DONE", types, roles)
                        self.i = start - 1;
                        break;
                    }
                    return Some(if non_ws { "X".to_string() } else { String::new() });
                } else if b == b'\\' {
                    has_esc = true;
                    self.i += 1;
                    let esc = *self.b.get(self.i)?;
                    if !matches!(esc, b'n' | b'r' | b't') {
                        non_ws = true;
                    }
                    if esc == b'u' {
                        self.i += 4;
                    }
                    self.i += 1;
                } else {
                    if !matches!(b, b' ' | b'\t' | b'\r' | b'\n') {
                        non_ws = true;
                    }
                    self.i += 1;
                }
            }
            if self.i >= self.b.len() {
                return None;
            }
            self.i += 1;
        }
        // Fast path: no escapes
        let mut has_esc = false;
        while self.i < self.b.len() {
            match self.b[self.i] {
                b'"' => {
                    let s = std::str::from_utf8(&self.b[start..self.i]).ok()?.to_string();
                    self.i += 1;
                    return Some(s);
                }
                b'\\' => {
                    has_esc = true;
                    break;
                }
                _ => self.i += 1,
            }
        }
        if !has_esc {
            return None;
        }
        let mut out = String::from(std::str::from_utf8(&self.b[start..self.i]).ok()?);
        while self.i < self.b.len() {
            let b = self.b[self.i];
            if b == b'"' {
                self.i += 1;
                return Some(out);
            }
            if b == b'\\' {
                self.i += 1;
                let esc = *self.b.get(self.i)?;
                self.i += 1;
                match esc {
                    b'"' => out.push('"'),
                    b'\\' => out.push('\\'),
                    b'/' => out.push('/'),
                    b'b' => out.push('\x08'),
                    b'f' => out.push('\x0c'),
                    b'n' => out.push('\n'),
                    b'r' => out.push('\r'),
                    b't' => out.push('\t'),
                    b'u' => {
                        let code = self.parse_hex4()?;
                        if (0xD800..=0xDBFF).contains(&code) {
                            if self.b.get(self.i..self.i + 2) == Some(b"\\u") {
                                self.i += 2;
                                let low = self.parse_hex4()?;
                                if (0xDC00..=0xDFFF).contains(&low) {
                                    let cp = 0x10000
                                        + (((code as u32 - 0xD800) << 10) | (low as u32 - 0xDC00));
                                    out.push(char::from_u32(cp).unwrap_or('\u{FFFD}'));
                                } else {
                                    out.push('\u{FFFD}');
                                }
                            } else {
                                out.push('\u{FFFD}');
                            }
                        } else {
                            out.push(char::from_u32(code as u32).unwrap_or('\u{FFFD}'));
                        }
                    }
                    _ => return None,
                }
            } else {
                let seg_start = self.i;
                while self.i < self.b.len() && self.b[self.i] != b'"' && self.b[self.i] != b'\\' {
                    self.i += 1;
                }
                out.push_str(std::str::from_utf8(&self.b[seg_start..self.i]).ok()?);
            }
        }
        None
    }
    fn parse_num(&mut self) -> Option<JVal> {
        let start = self.i;
        if self.b.get(self.i) == Some(&b'-') {
            self.i += 1;
        }
        while self.i < self.b.len() && matches!(self.b[self.i], b'0'..=b'9' | b'.' | b'e' | b'E' | b'+' | b'-') {
            self.i += 1;
        }
        let s = std::str::from_utf8(&self.b[start..self.i]).ok()?.to_string();
        if s.is_empty() {
            None
        } else {
            Some(JVal::Num(s))
        }
    }
    fn parse_arr(&mut self, depth: usize) -> Option<JVal> {
        self.i += 1;
        let mut arr = Vec::new();
        self.skip_ws();
        if self.b.get(self.i) == Some(&b']') {
            self.i += 1;
            return Some(JVal::Arr(arr));
        }
        loop {
            arr.push(self.parse_val(depth)?);
            self.skip_ws();
            match self.b.get(self.i)? {
                b',' => {
                    self.i += 1;
                }
                b']' => {
                    self.i += 1;
                    return Some(JVal::Arr(arr));
                }
                _ => return None,
            }
        }
    }
    fn parse_obj(&mut self, depth: usize) -> Option<JVal> {
        self.i += 1;
        let mut obj = Vec::new();
        self.skip_ws();
        if self.b.get(self.i) == Some(&b'}') {
            self.i += 1;
            return Some(JVal::Obj(obj));
        }
        loop {
            self.skip_ws();
            let k = self.parse_str(true)?;
            self.skip_ws();
            if *self.b.get(self.i)? != b':' {
                return None;
            }
            self.i += 1;
            let v = self.parse_val(depth)?;
            obj.push((k, v));
            self.skip_ws();
            match self.b.get(self.i)? {
                b',' => {
                    self.i += 1;
                }
                b'}' => {
                    self.i += 1;
                    return Some(JVal::Obj(obj));
                }
                _ => return None,
            }
        }
    }
}

fn parse_json(line: &str, elide_long: bool) -> Option<JVal> {
    let mut p = JsonParser::new(line, elide_long);
    let v = p.parse_val(0)?;
    p.skip_ws();
    if p.i == p.b.len() {
        Some(v)
    } else {
        None
    }
}

// --------------------------------------------------------------------------- Config & discovery

struct Config {
    mode: String,
    needle: String,
    provider: Option<String>,
    block_type: Option<String>,
    since: Option<String>,
    until: Option<String>,
    ignore_case: bool,
    max_files: usize,
    max_candidates: usize,
    claude_root: PathBuf,
    codex_root: PathBuf,
    gemini_root: PathBuf,
}

fn file_mtime_nanos(path: &Path) -> u128 {
    fs::metadata(path)
        .and_then(|m| m.modified())
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_nanos())
        .unwrap_or(0)
}

fn epoch_to_iso_utc(secs: u64) -> String {
    let days = secs / 86400;
    let rem = secs % 86400;
    let hh = rem / 3600;
    let mm = (rem % 3600) / 60;
    let ss = rem % 60;
    let z = days as i64 + 719468;
    let era = if z >= 0 { z } else { z - 146096 } / 146097;
    let doe = (z - era * 146097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let y = yoe as i64 + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let yr = if m <= 2 { y + 1 } else { y };
    format!("{:04}-{:02}-{:02}T{:02}:{:02}:{:02}Z", yr, m, d, hh, mm, ss)
}

fn date_in_range(ts: &str, since: &Option<String>, until: &Option<String>) -> bool {
    if ts.len() < 10 {
        return true;
    }
    let d = &ts[..10];
    if let Some(s) = since {
        if d < &s[..s.len().min(10)] {
            return false;
        }
    }
    if let Some(u) = until {
        if d > &u[..u.len().min(10)] {
            return false;
        }
    }
    true
}

fn walk_files(dir: &Path, filename_exact: Option<&str>, ext: &str, out: &mut Vec<PathBuf>) {
    let entries = match fs::read_dir(dir) {
        Ok(e) => e,
        Err(_) => return,
    };
    for entry in entries.flatten() {
        let ft = match entry.file_type() {
            Ok(t) => t,
            Err(_) => continue,
        };
        if ft.is_symlink() {
            continue;
        }
        let p = entry.path();
        if ft.is_dir() {
            walk_files(&p, filename_exact, ext, out);
        } else if ft.is_file() {
            if let Some(exact) = filename_exact {
                if p.file_name().and_then(|n| n.to_str()) == Some(exact) {
                    out.push(p);
                }
            } else if p.extension().and_then(|e| e.to_str()) == Some(ext) {
                out.push(p);
            }
        }
    }
}

fn discover_files(cfg: &Config) -> Vec<(u128, String, String, PathBuf)> {
    let want = |name: &str| cfg.provider.as_deref().map(|p| p == name).unwrap_or(true);
    let mut all: Vec<(u128, String, String, PathBuf)> = Vec::new();
    for (prov, root, exact) in [
        ("claude", &cfg.claude_root, None),
        ("codex", &cfg.codex_root, None),
        ("gemini", &cfg.gemini_root, Some("transcript.jsonl")),
    ] {
        if !want(prov) || !root.is_dir() {
            continue;
        }
        let mut paths = Vec::new();
        walk_files(root, exact, "jsonl", &mut paths);
        let mut with_m: Vec<(u128, PathBuf)> = paths.into_iter().map(|p| (file_mtime_nanos(&p), p)).collect();
        with_m.sort_by(|a, b| b.0.cmp(&a.0));
        with_m.truncate(cfg.max_files);
        for (mt, p) in with_m {
            let sid = if prov == "gemini" {
                p.parent()
                    .and_then(|x| x.parent())
                    .and_then(|x| x.parent())
                    .and_then(|x| x.file_name())
                    .and_then(|n| n.to_str())
                    .unwrap_or("unknown")
                    .to_string()
            } else {
                p.file_stem().and_then(|n| n.to_str()).unwrap_or("unknown").to_string()
            };
            all.push((mt, prov.to_string(), sid, p));
        }
    }
    all.sort_by(|a, b| b.0.cmp(&a.0));
    all
}

fn bytes_contain_exact(hay: &[u8], needle: &[u8]) -> bool {
    if needle.is_empty() {
        return true;
    }
    if needle.len() > hay.len() {
        return false;
    }
    let first = needle[0];
    let last_idx = hay.len() - needle.len();
    let mut i = 0;
    while i <= last_idx {
        if let Some(rel) = hay[i..=last_idx].iter().position(|&b| b == first) {
            let pos = i + rel;
            if &hay[pos..pos + needle.len()] == needle {
                return true;
            }
            i = pos + 1;
        } else {
            return false;
        }
    }
    false
}

fn bytes_contain_ascii_ci(hay: &[u8], needle_low: &[u8]) -> bool {
    if needle_low.is_empty() {
        return true;
    }
    if needle_low.len() > hay.len() {
        return false;
    }
    let first_lo = needle_low[0];
    let first_hi = first_lo.to_ascii_uppercase();
    let last_idx = hay.len() - needle_low.len();
    let mut i = 0;
    while i <= last_idx {
        let b = hay[i];
        if b == first_lo || b == first_hi {
            let mut ok = true;
            for j in 1..needle_low.len() {
                if hay[i + j].to_ascii_lowercase() != needle_low[j] {
                    ok = false;
                    break;
                }
            }
            if ok {
                return true;
            }
        }
        i += 1;
    }
    false
}

fn can_byte_prefilter(needle: &str) -> bool {
    needle.bytes().all(|b| b >= 0x20 && b < 0x7f && b != b'"' && b != b'\\')
}

fn text_matches(text: &str, cfg: &Config, needle_bytes: &[u8], needle_low: &[u8], needle_lower_utf8: &str) -> bool {
    if !cfg.ignore_case {
        bytes_contain_exact(text.as_bytes(), needle_bytes)
    } else if cfg.needle.is_ascii() {
        bytes_contain_ascii_ci(text.as_bytes(), needle_low)
    } else {
        text.to_lowercase().contains(needle_lower_utf8)
    }
}

// --------------------------------------------------------------------------- Exact turn extraction

fn py_or_str(v: Option<&JVal>) -> String {
    match v {
        Some(x) if x.is_truthy() => x.to_py_str(),
        _ => String::new(),
    }
}

fn extract_content_blocks(content: Option<&JVal>) -> Vec<(&'static str, String, String)> {
    let mut out = Vec::new();
    let Some(c) = content else {
        return out;
    };
    match c {
        JVal::Str(s) => {
            if !s.trim().is_empty() {
                out.push(("text", String::new(), s.clone()));
            }
        }
        JVal::Arr(items) => {
            for item in items {
                match item {
                    JVal::Str(s) => {
                        if !s.trim().is_empty() {
                            out.push(("text", String::new(), s.clone()));
                        }
                    }
                    JVal::Obj(_) => {
                        let itype = py_or_str(item.get("type"));
                        match itype.as_str() {
                            "text" | "output_text" | "input_text" => {
                                let txt = py_or_str(item.get("text"));
                                if !txt.trim().is_empty() {
                                    out.push(("text", String::new(), txt));
                                }
                            }
                            "thinking" => {
                                let t1 = py_or_str(item.get("thinking"));
                                let txt = if !t1.is_empty() { t1 } else { py_or_str(item.get("text")) };
                                if !txt.trim().is_empty() {
                                    out.push(("thinking", String::new(), txt));
                                }
                            }
                            "tool_use" | "function_call" => {
                                let tname = py_or_str(item.get("name"));
                                let inp_val = item
                                    .get("input")
                                    .filter(|v| v.is_truthy())
                                    .or_else(|| item.get("arguments").filter(|v| v.is_truthy()));
                                let inp = match inp_val {
                                    Some(v) => v.to_py_json(),
                                    None => "{}".to_string(),
                                };
                                out.push(("tool_use", tname.clone(), format!("[{tname}] {inp}")));
                            }
                            "tool_result" | "function_call_output" => {
                                let tname = py_or_str(item.get("name"));
                                let raw = item
                                    .get("content")
                                    .filter(|v| v.is_truthy())
                                    .or_else(|| item.get("output").filter(|v| v.is_truthy()));
                                let txt = match raw {
                                    None => String::new(),
                                    Some(JVal::Arr(xs)) => xs
                                        .iter()
                                        .map(|x| {
                                            if x.as_obj().is_some() {
                                                let t = py_or_str(x.get("text"));
                                                if !t.is_empty() { t } else { x.to_py_str() }
                                            } else {
                                                x.to_py_str()
                                            }
                                        })
                                        .collect::<Vec<_>>()
                                        .join("\n"),
                                    Some(v) => v.to_py_str(),
                                };
                                if !txt.trim().is_empty() {
                                    out.push(("tool_result", tname, txt));
                                }
                            }
                            _ => {}
                        }
                    }
                    _ => {}
                }
            }
        }
        _ => {}
    }
    out
}

struct MatchedTurn {
    provider: String,
    session_id: String,
    seq: usize,
    ts: String,
    role: String,
    block_type: &'static str,
    tool_name: String,
    text: String,
}

fn scan_file_turns(
    mtime_ns: u128,
    prov: &str,
    sid: &str,
    path: &Path,
    cfg: &Config,
    needle_bytes: &[u8],
    needle_low: &[u8],
    needle_lower_utf8: &str,
    prefilter_ok: bool,
) -> Vec<MatchedTurn> {
    let fallback_ts = epoch_to_iso_utc((mtime_ns / 1_000_000_000) as u64);
    if !date_in_range(&fallback_ts, &cfg.since, &cfg.until) {
        return Vec::new();
    }
    let bytes = match fs::read(path) {
        Ok(b) => b,
        Err(_) => return Vec::new(),
    };
    if prefilter_ok {
        let hit = if !cfg.ignore_case {
            bytes_contain_exact(&bytes, needle_bytes)
        } else {
            bytes_contain_ascii_ci(&bytes, needle_low)
        };
        if !hit && !bytes_contain_exact(&bytes, b"\\u") {
            return Vec::new();
        }
    }

    let text_blob = String::from_utf8_lossy(&bytes);
    let mut seq = 0usize;
    let mut out = Vec::new();

    for line in text_blob.lines() {
        if seq >= 20000 {
            break;
        }
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        // Zero-drift fast skip of JSONL lines that CANNOT emit turns in Python parse_session_turns
        // (bypassed whenever the line contains `\u` escapes so escaped type strings still decode):
        let lb = trimmed.as_bytes();
        let line_has_u = bytes_contain_exact(lb, b"\\u");
        if !line_has_u {
            if prov == "codex"
                && !bytes_contain_exact(lb, b"response_item")
                && !bytes_contain_exact(lb, b"user_message")
                && !bytes_contain_exact(lb, b"agent_message")
            {
                continue;
            }
            if prov == "claude"
                && !bytes_contain_exact(lb, b"\"user\"")
                && !bytes_contain_exact(lb, b"\"assistant\"")
            {
                continue;
            }
        }
        let line_may_match = if prefilter_ok {
            line_has_u
                || if !cfg.ignore_case {
                    bytes_contain_exact(lb, needle_bytes)
                } else {
                    bytes_contain_ascii_ci(lb, needle_low)
                }
        } else {
            true
        };
        let Some(obj) = parse_json(trimmed, !line_may_match) else {
            continue;
        };
        if obj.as_obj().is_none() {
            continue;
        }

        let ts_raw = py_or_str(obj.get("timestamp"))
            .or_else_empty(|| py_or_str(obj.get("ts")))
            .or_else_empty(|| py_or_str(obj.get("created_at")));
        let ts = if ts_raw.is_empty() { fallback_ts.clone() } else { ts_raw };

        let mut role = String::new();
        let mut blocks: Vec<(&'static str, String, String)> = Vec::new();

        match prov {
            "claude" => {
                let otype = py_or_str(obj.get("type"));
                if otype != "user" && otype != "assistant" {
                    continue;
                }
                role = otype;
                let content = obj
                    .get("message")
                    .and_then(|m| if m.as_obj().is_some() { m.get("content") } else { None })
                    .or_else(|| obj.get("content"));
                blocks = extract_content_blocks(content);
            }
            "codex" => {
                let otype = py_or_str(obj.get("type"));
                let payload = obj.get("payload").filter(|v| v.as_obj().is_some());
                if otype == "session_meta" {
                    continue;
                }
                if otype == "response_item" {
                    if let Some(p) = payload {
                        let ptype = py_or_str(p.get("type"));
                        if ptype == "message" {
                            let r = py_or_str(p.get("role"));
                            role = if r.is_empty() { "assistant".into() } else { r };
                            blocks = extract_content_blocks(p.get("content"));
                        } else if ptype == "function_call" {
                            role = "assistant".into();
                            let tname = py_or_str(p.get("name"));
                            let args_str = py_or_str(p.get("arguments"));
                            blocks.push(("tool_use", tname.clone(), format!("[{tname}] {args_str}")));
                        } else if ptype == "function_call_output" {
                            role = "tool".into();
                            let out_txt = py_or_str(p.get("output"));
                            if !out_txt.trim().is_empty() {
                                blocks.push(("tool_result", py_or_str(p.get("call_id")), out_txt));
                            }
                        }
                    }
                } else if otype == "event_msg" {
                    if let Some(p) = payload {
                        let ptype = py_or_str(p.get("type"));
                        if ptype == "user_message" || ptype == "agent_message" {
                            role = if ptype == "user_message" { "user".into() } else { "assistant".into() };
                            let txt = py_or_str(p.get("message")).or_else_empty(|| py_or_str(p.get("text")));
                            if !txt.trim().is_empty() {
                                blocks.push(("text", String::new(), txt));
                            }
                        }
                    }
                }
            }
            "gemini" => {
                let otype = py_or_str(obj.get("type"));
                if otype == "USER_INPUT" {
                    role = "user".into();
                    let mut txt = py_or_str(obj.get("text"))
                        .or_else_empty(|| py_or_str(obj.get("content")))
                        .or_else_empty(|| py_or_str(obj.get("message")));
                    if txt.is_empty() {
                        if let Some(JVal::Arr(parts)) = obj.get("parts") {
                            txt = parts
                                .iter()
                                .filter(|p| p.as_obj().is_some())
                                .map(|p| py_or_str(p.get("text")))
                                .collect::<Vec<_>>()
                                .join("\n");
                        }
                    }
                    if !txt.trim().is_empty() {
                        blocks.push(("text", String::new(), txt));
                    }
                } else if otype == "PLANNER_RESPONSE" {
                    role = "assistant".into();
                    let txt = py_or_str(obj.get("response"))
                        .or_else_empty(|| py_or_str(obj.get("text")))
                        .or_else_empty(|| py_or_str(obj.get("content")));
                    if !txt.trim().is_empty() {
                        blocks.push(("text", String::new(), txt));
                    }
                    let thought = py_or_str(obj.get("thinking")).or_else_empty(|| py_or_str(obj.get("thought")));
                    if !thought.trim().is_empty() {
                        blocks.push(("thinking", String::new(), thought));
                    }
                } else if matches!(otype.as_str(), "GENERIC" | "TOOL_CALL" | "TOOL_RESULT") {
                    let tname = py_or_str(obj.get("tool")).or_else_empty(|| py_or_str(obj.get("name")));
                    let err = py_or_str(obj.get("error"));
                    let out_txt = py_or_str(obj.get("output"))
                        .or_else_empty(|| py_or_str(obj.get("result")))
                        .or_else_empty(|| py_or_str(obj.get("message")));
                    if !err.is_empty() {
                        role = "tool".into();
                        blocks.push(("tool_result", tname, format!("ERROR: {err}")));
                    } else if !out_txt.trim().is_empty() && out_txt.trim() != "DONE" {
                        role = "tool".into();
                        blocks.push(("tool_result", tname, out_txt));
                    }
                }
            }
            _ => {}
        }

        let role_final = if role.is_empty() { "assistant".to_string() } else { role };
        if !line_may_match {
            seq += blocks.len();
            continue;
        }
        for (btype, tname, txt) in blocks {
            let cur_seq = seq;
            seq += 1;
            if let Some(ref want_bt) = cfg.block_type {
                if want_bt != btype {
                    continue;
                }
            }
            if !date_in_range(&ts, &cfg.since, &cfg.until) {
                continue;
            }
            if text_matches(&txt, cfg, needle_bytes, needle_low, needle_lower_utf8) {
                out.push(MatchedTurn {
                    provider: prov.to_string(),
                    session_id: sid.to_string(),
                    seq: cur_seq,
                    ts: ts.clone(),
                    role: role_final.clone(),
                    block_type: btype,
                    tool_name: tname,
                    text: txt,
                });
            }
        }
    }
    out
}

trait StrOrEmpty {
    fn or_else_empty<F: FnOnce() -> String>(self, f: F) -> String;
}
impl StrOrEmpty for String {
    fn or_else_empty<F: FnOnce() -> String>(self, f: F) -> String {
        if self.is_empty() { f() } else { self }
    }
}

fn file_matches_filter(mtime_ns: u128, path: &Path, cfg: &Config, needle_bytes: &[u8], needle_low: &[u8]) -> bool {
    let ts = epoch_to_iso_utc((mtime_ns / 1_000_000_000) as u64);
    if !date_in_range(&ts, &cfg.since, &cfg.until) {
        return false;
    }
    let bytes = match fs::read(path) {
        Ok(b) => b,
        Err(_) => return false,
    };
    if !cfg.ignore_case {
        bytes_contain_exact(&bytes, needle_bytes)
    } else if cfg.needle.is_ascii() {
        bytes_contain_ascii_ci(&bytes, needle_low)
    } else {
        String::from_utf8_lossy(&bytes).to_lowercase().contains(&cfg.needle.to_lowercase())
    }
}

fn parse_args() -> Result<Config, String> {
    let args: Vec<String> = env::args().collect();
    if args.len() < 2 || !matches!(args[1].as_str(), "filter" | "scan-turns" | "scan") {
        return Err("usage: layer3-fastscan <scan-turns|filter> --needle <str> [...]".into());
    }
    let mode = args[1].clone();
    let mut needle = String::new();
    let mut provider = None;
    let mut block_type = None;
    let mut since = None;
    let mut until = None;
    let mut ignore_case = false;
    let mut max_files = 80usize;
    let mut max_candidates = 200usize;
    let home = env::var("HOME").ok().filter(|v| !v.trim().is_empty());
    let mut claude_root = home
        .as_ref()
        .map(|h| PathBuf::from(h).join(".claude/projects"))
        .unwrap_or_default();
    let mut codex_root = home
        .as_ref()
        .map(|h| PathBuf::from(h).join(".codex/sessions"))
        .unwrap_or_default();
    let mut gemini_root = home
        .as_ref()
        .map(|h| PathBuf::from(h).join(".gemini/antigravity-cli/brain"))
        .unwrap_or_default();

    let mut i = 2;
    while i < args.len() {
        match args[i].as_str() {
            "--needle" => { i += 1; needle = args.get(i).cloned().unwrap_or_default(); }
            "--provider" => { i += 1; provider = args.get(i).cloned(); }
            "--block-type" => { i += 1; block_type = args.get(i).cloned(); }
            "--since" => { i += 1; since = args.get(i).cloned(); }
            "--until" => { i += 1; until = args.get(i).cloned(); }
            "--ignore-case" | "-i" => { ignore_case = true; }
            "--max-files" => { i += 1; max_files = args.get(i).and_then(|s| s.parse().ok()).unwrap_or(80); }
            "--max-candidates" => { i += 1; max_candidates = args.get(i).and_then(|s| s.parse().ok()).unwrap_or(200); }
            "--claude-root" => { i += 1; claude_root = PathBuf::from(args.get(i).cloned().unwrap_or_default()); }
            "--codex-root" => { i += 1; codex_root = PathBuf::from(args.get(i).cloned().unwrap_or_default()); }
            "--gemini-root" => { i += 1; gemini_root = PathBuf::from(args.get(i).cloned().unwrap_or_default()); }
            other => return Err(format!("unknown arg: {other}")),
        }
        i += 1;
    }
    if needle.trim().is_empty() {
        return Err("needle must not be empty".into());
    }
    Ok(Config {
        mode, needle, provider, block_type, since, until, ignore_case, max_files, max_candidates,
        claude_root, codex_root, gemini_root,
    })
}

fn main() {
    let cfg = match parse_args() {
        Ok(c) => c,
        Err(e) => {
            eprintln!("error: {e}");
            std::process::exit(2);
        }
    };
    let targets = discover_files(&cfg);
    let files_scanned = targets.len();
    let needle_bytes = cfg.needle.as_bytes().to_vec();
    let needle_low: Vec<u8> = cfg.needle.bytes().map(|b| b.to_ascii_lowercase()).collect();
    let needle_lower_utf8 = cfg.needle.to_lowercase();
    let prefilter_ok = can_byte_prefilter(&cfg.needle);
    let n_threads = thread::available_parallelism().map(|n| n.get()).unwrap_or(4).min(8).max(1);
    let cursor = AtomicUsize::new(0);

    if cfg.mode == "filter" {
        let mut matched_indices: Vec<usize> = thread::scope(|s| {
            let mut handles = Vec::with_capacity(n_threads);
            for _ in 0..n_threads {
                let targets_ref = &targets;
                let cfg_ref = &cfg;
                let cursor_ref = &cursor;
                let nb = &needle_bytes;
                let nl = &needle_low;
                handles.push(s.spawn(move || {
                    let mut local = Vec::new();
                    loop {
                        let idx = cursor_ref.fetch_add(1, Ordering::Relaxed);
                        if idx >= targets_ref.len() {
                            break;
                        }
                        let (mt, _, _, ref path) = targets_ref[idx];
                        if file_matches_filter(mt, path, cfg_ref, nb, nl) {
                            local.push(idx);
                        }
                    }
                    local
                }));
            }
            let mut merged = Vec::new();
            for h in handles {
                if let Ok(part) = h.join() {
                    merged.extend(part);
                }
            }
            merged
        });
        matched_indices.sort_unstable();
        let mut out = format!("{{\"files_scanned\":{},\"matches\":[", files_scanned);
        for (k, &idx) in matched_indices.iter().enumerate() {
            if k > 0 {
                out.push(',');
            }
            let (_, ref prov, ref sid, ref path) = targets[idx];
            out.push_str(&format!(
                "{{\"provider\":\"{}\",\"session_id\":\"{}\",\"path\":\"{}\"}}",
                json_escape(prov),
                json_escape(sid),
                json_escape(&path.to_string_lossy()),
            ));
        }
        out.push_str("]}");
        println!("{out}");
        return;
    }

    // `scan-turns` mode: wave-batched parallel turn extraction preserving exact file-index + seq order.
    // Processing ordered waves of `wave_size` files stops early as soon as `max_candidates` hits are
    // collected from the newest files, avoiding scanning older files that cannot change the result.
    let wave_size = (n_threads * 2).max(8);
    let mut emitted_turns: Vec<MatchedTurn> = Vec::new();
    let mut wave_start = 0usize;
    while wave_start < targets.len() && emitted_turns.len() < cfg.max_candidates {
        let wave_end = (wave_start + wave_size).min(targets.len());
        let wave_cursor = AtomicUsize::new(wave_start);
        let mut wave_res: Vec<(usize, Vec<MatchedTurn>)> = thread::scope(|s| {
            let mut handles = Vec::with_capacity(n_threads);
            for _ in 0..n_threads {
                let targets_ref = &targets;
                let cfg_ref = &cfg;
                let cursor_ref = &wave_cursor;
                let nb = &needle_bytes;
                let nl = &needle_low;
                let nlu = &needle_lower_utf8;
                handles.push(s.spawn(move || {
                    let mut local = Vec::new();
                    loop {
                        let idx = cursor_ref.fetch_add(1, Ordering::Relaxed);
                        if idx >= wave_end {
                            break;
                        }
                        let (mt, ref prov, ref sid, ref path) = targets_ref[idx];
                        let turns = scan_file_turns(mt, prov, sid, path, cfg_ref, nb, nl, nlu, prefilter_ok);
                        if !turns.is_empty() {
                            local.push((idx, turns));
                        }
                    }
                    local
                }));
            }
            let mut merged = Vec::new();
            for h in handles {
                if let Ok(part) = h.join() {
                    merged.extend(part);
                }
            }
            merged
        });
        wave_res.sort_unstable_by_key(|(idx, _)| *idx);
        for (_, turns) in wave_res {
            for t in turns {
                emitted_turns.push(t);
                if emitted_turns.len() >= cfg.max_candidates {
                    break;
                }
            }
            if emitted_turns.len() >= cfg.max_candidates {
                break;
            }
        }
        wave_start = wave_end;
    }

    let mut out = format!("{{\"files_scanned\":{},\"turns\":[", wave_start);
    for (k, t) in emitted_turns.iter().enumerate() {
        if k > 0 {
            out.push(',');
        }
        out.push_str(&format!(
            "{{\"provider\":\"{}\",\"session_id\":\"{}\",\"seq\":{},\"ts\":\"{}\",\"role\":\"{}\",\"block_type\":\"{}\",\"tool_name\":\"{}\",\"text\":\"{}\"}}",
            json_escape(&t.provider),
            json_escape(&t.session_id),
            t.seq,
            json_escape(&t.ts),
            json_escape(&t.role),
            t.block_type,
            json_escape(&t.tool_name),
            json_escape(&t.text),
        ));
    }
    out.push_str("]}");
    println!("{out}");
}
