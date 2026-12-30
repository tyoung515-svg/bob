//! FB F3: text helpers for pc.read paging, pc.edit and pc.search. No file access here.

pub const LINE_CHARS: usize = 2000;
pub const MAX_LINES: usize = 2000;

fn clip(line: &str) -> String {
    if line.chars().count() <= LINE_CHARS {
        return line.to_string();
    }
    let kept: String = line.chars().take(LINE_CHARS).collect();
    format!("{kept} …[+{} chars]", line.chars().count() - LINE_CHARS)
}

/// Split keeping no line endings; a final newline does not make an extra empty line.
fn lines(text: &str) -> Vec<&str> {
    let mut out: Vec<&str> = text.split('\n').map(|l| l.strip_suffix('\r').unwrap_or(l)).collect();
    if text.ends_with('\n') {
        out.pop();
    }
    out
}

/// `N|text` lines from a 1-based offset, with a trailing range note.
pub fn read_lines(text: &str, offset: usize, limit: usize) -> (String, usize, Option<usize>) {
    let all = lines(text);
    let total = all.len();
    let start = offset.max(1);
    let limit = limit.clamp(1, MAX_LINES);
    let mut out = String::new();
    let mut end = start.saturating_sub(1);
    for (n, line) in all.iter().enumerate().skip(start - 1).take(limit) {
        out.push_str(&format!("{}|{}\n", n + 1, clip(line)));
        end = n + 1;
    }
    let next = (end < total).then_some(end + 1);
    if total == 0 {
        out.push_str("[empty file]");
    } else if start > total {
        out.push_str(&format!("[offset {start} is past the end; the file has {total} lines]"));
    } else {
        match next {
            Some(n) => out.push_str(&format!("[lines {start}-{end} of {total}; next offset {n}]")),
            None => out.push_str(&format!("[lines {start}-{end} of {total}; end]")),
        }
    }
    (out, total, next)
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Ending {
    Lf,
    Crlf,
    Mixed,
}
fn ending(text: &str) -> Ending {
    let crlf = text.matches("\r\n").count();
    let lf = text.matches('\n').count();
    if crlf == 0 {
        Ending::Lf
    } else if crlf == lf {
        Ending::Crlf
    } else {
        Ending::Mixed
    }
}
fn to_ending(text: &str, e: Ending) -> String {
    let lf = text.replace("\r\n", "\n");
    if e == Ending::Crlf { lf.replace('\n', "\r\n") } else { lf }
}

/// Which matching rule made an edit apply.
pub type Strategy = &'static str;

fn count_exact(text: &str, old: &str) -> usize {
    text.matches(old).count()
}

/// Apply old -> new. Exact first, then line endings adapted to the file, then whole-line
/// matches ignoring trailing whitespace, then ignoring indentation. Each fallback only
/// applies when it is unambiguous (or replace_all). Refuses with the match count otherwise.
pub(crate) const CAN: &[&str] = &["edits"];
/// Of one file in one step; the server has the same number.
pub(crate) const MANY: usize = 200;

/// The edit of one step: old and new, or a list of them in order. All or none.
pub fn edit_args(text: &str, args: &serde_json::Value) -> Result<(String, Strategy), String> {
    let one = |text: &str, e: &serde_json::Value| edit(text, e["old"].as_str().ok_or("Missing old text")?, e["new"].as_str().ok_or("Missing new text")?,
        e["replace_all"].as_bool().unwrap_or(false));
    let Some(list) = args["edits"].as_array() else { return one(text, args) };
    let (mut now, mut how) = (text.to_string(), "exact");
    for (n, e) in list.iter().enumerate() {
        let (after, by) = one(&now, e).map_err(|why| format!("Edit {} of {}: {why}. Nothing was changed.", n + 1, list.len()))?;
        now = after;
        if by != "exact" { how = by; }
    }
    Ok((now, how))
}

pub fn edit(text: &str, old: &str, new: &str, replace_all: bool) -> Result<(String, Strategy), String> {
    if old.is_empty() {
        return Err("old must not be empty".into());
    }
    if old == new {
        return Err("old and new are the same; nothing to change".into());
    }
    let e = ending(text);
    let pick = |n: usize| -> Option<Result<(), String>> {
        match n {
            0 => None,
            1 => Some(Ok(())),
            n if replace_all => { let _ = n; Some(Ok(())) }
            n => Some(Err(format!("old matches {n} places; add surrounding lines to make it unique, or set replace_all"))),
        }
    };
    // 1. exact
    if let Some(r) = pick(count_exact(text, old)) {
        r?;
        let new_text = if e == Ending::Mixed { new.to_string() } else { to_ending(new, e) };
        let out = if replace_all { text.replace(old, &new_text) } else { text.replacen(old, &new_text, 1) };
        return Ok((out, "exact"));
    }
    // 2. line endings adapted to the file
    if e != Ending::Mixed {
        let (o, n) = (to_ending(old, e), to_ending(new, e));
        if o != old {
            if let Some(r) = pick(count_exact(text, &o)) {
                r?;
                let out = if replace_all { text.replace(&o, &n) } else { text.replacen(&o, &n, 1) };
                return Ok((out, "line endings"));
            }
        }
    }
    // 3 and 4. whole lines, ignoring trailing whitespace, then indentation
    let trailing = |s: &str| s.trim_end().to_string();
    let indent = |s: &str| s.trim().to_string();
    for (rule, norm) in [("trailing whitespace", &trailing as &dyn Fn(&str) -> String), ("indentation", &indent)] {
        if let Some(out) = line_edit(text, old, new, replace_all, norm, rule == "indentation")? {
            return Ok((out, rule));
        }
    }
    Err("old was not found in the file (also tried matching line endings, trailing whitespace and indentation). Read the file again and copy the exact text".into())
}

fn leading(s: &str) -> &str {
    &s[..s.len() - s.trim_start().len()]
}

fn line_edit(text: &str, old: &str, new: &str, replace_all: bool, norm: &dyn Fn(&str) -> String, reindent: bool) -> Result<Option<String>, String> {
    let file: Vec<&str> = text.split_inclusive('\n').collect();
    let olds: Vec<&str> = lines(old);
    if olds.is_empty() || olds.iter().all(|l| l.trim().is_empty()) {
        return Ok(None);
    }
    let want: Vec<String> = olds.iter().map(|l| norm(l)).collect();
    let body = |l: &str| l.strip_suffix('\n').map(|x| x.strip_suffix('\r').unwrap_or(x)).unwrap_or(l).to_string();
    let mut hits = vec![];
    let mut i = 0;
    while i + olds.len() <= file.len() {
        if (0..olds.len()).all(|k| norm(&body(file[i + k])) == want[k]) {
            hits.push(i);
            i += olds.len();
        } else {
            i += 1;
        }
    }
    match hits.len() {
        0 => return Ok(None),
        1 => {}
        n if !replace_all => return Err(format!("old matches {n} places (ignoring whitespace); add surrounding lines to make it unique, or set replace_all")),
        _ => {}
    }
    let e = ending(text);
    let eol = if e == Ending::Crlf { "\r\n" } else { "\n" };
    let mut out = String::new();
    let mut at = 0;
    for &h in &hits {
        for l in &file[at..h] {
            out.push_str(l);
        }
        let first = body(file[h]);
        let (have, had) = (leading(&first).to_string(), leading(olds[0]).to_string());
        let last = file[h + olds.len() - 1];
        let last_eol = if last.ends_with("\r\n") { "\r\n" } else if last.ends_with('\n') { "\n" } else { "" };
        let news = lines(new);
        for (k, l) in news.iter().enumerate() {
            let l = if reindent && l.starts_with(had.as_str()) { format!("{have}{}", &l[had.len()..]) } else { l.to_string() };
            out.push_str(&l);
            out.push_str(if k + 1 == news.len() { last_eol } else { eol });
        }
        at = h + olds.len();
    }
    for l in &file[at..] {
        out.push_str(l);
    }
    Ok(Some(out))
}

/// Unified diff with 3 lines of context, capped at `cap` bytes.
pub fn unified_diff(before: &str, after: &str, path: &str, cap: usize) -> String {
    // An empty file has no line, not one empty line.
    let [a, b] = [before, after].map(|text| if text.is_empty() { vec![] } else { lines(text) });
    let mut pre = 0;
    while pre < a.len() && pre < b.len() && a[pre] == b[pre] {
        pre += 1;
    }
    let mut suf = 0;
    while suf < a.len() - pre && suf < b.len() - pre && a[a.len() - 1 - suf] == b[b.len() - 1 - suf] {
        suf += 1;
    }
    let (am, bm) = (&a[pre..a.len() - suf], &b[pre..b.len() - suf]);
    // Edit script over the changed middle: LCS when small, else one replace block.
    let mut ops: Vec<(char, &str)> = vec![];
    if am.len() * bm.len() <= 4_000_000 {
        let (n, m) = (am.len(), bm.len());
        let mut dp = vec![0u32; (n + 1) * (m + 1)];
        for i in (0..n).rev() {
            for j in (0..m).rev() {
                dp[i * (m + 1) + j] = if am[i] == bm[j] {
                    dp[(i + 1) * (m + 1) + j + 1] + 1
                } else {
                    dp[(i + 1) * (m + 1) + j].max(dp[i * (m + 1) + j + 1])
                };
            }
        }
        let (mut i, mut j) = (0, 0);
        while i < n || j < m {
            if i < n && j < m && am[i] == bm[j] {
                ops.push((' ', am[i]));
                i += 1;
                j += 1;
            } else if i < n && (j == m || dp[(i + 1) * (m + 1) + j] >= dp[i * (m + 1) + j + 1]) {
                ops.push(('-', am[i]));
                i += 1;
            } else {
                ops.push(('+', bm[j]));
                j += 1;
            }
        }
    } else {
        ops.extend(am.iter().map(|l| ('-', *l)));
        ops.extend(bm.iter().map(|l| ('+', *l)));
    }
    let mut all: Vec<(char, &str)> = a[..pre].iter().map(|l| (' ', *l)).collect();
    all.extend(ops);
    all.extend(a[a.len() - suf..].iter().map(|l| (' ', *l)));
    // Hunks around changes.
    let changed: Vec<usize> = all.iter().enumerate().filter(|(_, (c, _))| *c != ' ').map(|(i, _)| i).collect();
    let mut out = format!("--- a/{path}\n+++ b/{path}\n");
    if changed.is_empty() {
        return out;
    }
    let mut groups: Vec<(usize, usize)> = vec![];
    for &c in &changed {
        let (s, e) = (c.saturating_sub(3), (c + 4).min(all.len()));
        match groups.last_mut() {
            Some(g) if s <= g.1 => g.1 = e,
            _ => groups.push((s, e)),
        }
    }
    for (s, e) in groups {
        let (mut oa, mut ob) = (1usize, 1usize);
        for (c, _) in &all[..s] {
            if *c != '+' { oa += 1; }
            if *c != '-' { ob += 1; }
        }
        let la = all[s..e].iter().filter(|(c, _)| *c != '+').count();
        let lb = all[s..e].iter().filter(|(c, _)| *c != '-').count();
        out.push_str(&format!("@@ -{oa},{la} +{ob},{lb} @@\n"));
        for (c, l) in &all[s..e] {
            out.push(*c);
            out.push_str(&clip(l));
            out.push('\n');
            if out.len() > cap {
                let mut cut = cap;
                while !out.is_char_boundary(cut) { cut -= 1; }
                out.truncate(cut);
                out.push_str("\n[diff truncated]\n");
                return out;
            }
        }
    }
    out
}

/// The same, cut at `cap`, with how many lines came and went in all of it.
pub fn counted_diff(before: &str, after: &str, path: &str, cap: usize) -> (String, usize, usize) {
    let whole = unified_diff(before, after, path, usize::MAX);
    let count = |mark: char| whole.lines().skip(2).filter(|l| l.starts_with(mark)).count();
    let (added, removed) = (count('+'), count('-'));
    (if whole.len() > cap { unified_diff(before, after, path, cap) } else { whole }, added, removed)
}

/// Glob for file names or relative paths: `*` (no slash), `**` (any), `?`, `{a,b}`.
pub fn glob_regex(glob: &str) -> Result<regex::Regex, String> {
    if glob.len() > 200 {
        return Err("glob is too long".into());
    }
    let mut rx = String::from("(?i)^");
    let chars: Vec<char> = glob.replace('\\', "/").chars().collect();
    let mut i = 0;
    let mut brace = 0;
    while i < chars.len() {
        match chars[i] {
            '*' if chars.get(i + 1) == Some(&'*') => {
                rx.push_str(".*");
                i += 1;
                if chars.get(i + 1) == Some(&'/') { i += 1; rx.push_str("/?"); }
            }
            '*' => rx.push_str("[^/]*"),
            '?' => rx.push_str("[^/]"),
            '{' => { brace += 1; rx.push_str("(?:"); }
            '}' if brace > 0 => { brace -= 1; rx.push(')'); }
            ',' if brace > 0 => rx.push('|'),
            c => rx.push_str(&regex::escape(&c.to_string())),
        }
        i += 1;
    }
    if brace != 0 {
        return Err("glob has an unclosed {".into());
    }
    rx.push('$');
    regex::Regex::new(&rx).map_err(|e| format!("bad glob: {e}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn read_lines_pages_and_clips() {
        let text = "a\nb\nc\nd\n";
        let (out, total, next) = read_lines(text, 2, 2);
        assert_eq!(out, "2|b\n3|c\n[lines 2-3 of 4; next offset 4]");
        assert_eq!((total, next), (4, Some(4)));
        assert!(read_lines(text, 4, 10).0.ends_with("[lines 4-4 of 4; end]"));
        assert!(read_lines(text, 9, 10).0.contains("past the end"));
        let long = "x".repeat(2500);
        assert!(read_lines(&long, 1, 1).0.contains("…[+500 chars]"));
        assert_eq!(read_lines("a\r\nb\r\n", 1, 5).0, "1|a\n2|b\n[lines 1-2 of 2; end]");
    }

    #[test]
    fn edit_exact_and_ambiguity() {
        assert_eq!(edit("let x = 1;\n", "1", "2", false).unwrap(), ("let x = 2;\n".into(), "exact"));
        let err = edit("a a a", "a", "b", false).unwrap_err();
        assert!(err.contains("matches 3 places"), "{err}");
        assert_eq!(edit("a a a", "a", "b", true).unwrap().0, "b b b");
        assert!(edit("abc", "zzz", "y", false).unwrap_err().contains("not found"));
        assert!(edit("abc", "", "y", false).is_err());
    }

    #[test]
    fn edit_keeps_crlf_files_crlf() {
        let file = "fn a() {\r\n    one();\r\n}\r\n";
        let (out, how) = edit(file, "    one();\n}", "    two();\n    three();\n}", false).unwrap();
        assert_eq!(how, "line endings");
        assert_eq!(out, "fn a() {\r\n    two();\r\n    three();\r\n}\r\n");
        // An exact single-line match in a CRLF file still writes CRLF for new lines.
        let (out, _) = edit(file, "one();", "one();\ntwo();", false).unwrap();
        assert_eq!(out, "fn a() {\r\n    one();\r\ntwo();\r\n}\r\n");
    }

    #[test]
    fn edit_tolerates_trailing_whitespace_and_indentation() {
        let file = "def f():\n    x = 1   \n    return x\n";
        let (out, how) = edit(file, "x = 1\nreturn x", "x = 2\nreturn x", false).unwrap();
        assert_eq!(how, "indentation");
        assert_eq!(out, "def f():\n    x = 2\n    return x\n");
        let (out, how) = edit(file, "    x = 1\n    return x\n", "    y = 1\n    return y\n", false).unwrap();
        assert_eq!(how, "trailing whitespace");
        assert_eq!(out, "def f():\n    y = 1\n    return y\n");
        let twice = "  a\n  b\n  a\n";
        assert!(edit(twice, "a", "c", false).unwrap_err().contains("2 places"));
    }

    #[test]
    fn diff_shows_hunks_with_context() {
        let before = (1..=20).map(|n| format!("line {n}\n")).collect::<String>();
        let after = before.replace("line 10\n", "line ten\nline 10.5\n");
        let d = unified_diff(&before, &after, "x.txt", 10_000);
        assert!(d.starts_with("--- a/x.txt\n+++ b/x.txt\n@@ -7,7 +7,8 @@\n"), "{d}");
        assert!(d.contains("-line 10\n+line ten\n+line 10.5\n"));
        assert!(d.contains(" line 9\n") && d.contains(" line 13\n") && !d.contains("line 14"));
        assert!(unified_diff(&before, &after, "x", 60).ends_with("[diff truncated]\n"));
    }

    #[test]
    fn globs() {
        let g = glob_regex("*.rs").unwrap();
        assert!(g.is_match("main.rs") && !g.is_match("src/main.rs") && !g.is_match("main.rsx"));
        let g = glob_regex("src/**/*.{ts,tsx}").unwrap();
        assert!(g.is_match("src/a/b/c.tsx") && g.is_match("src/c.ts") && !g.is_match("lib/c.ts"));
        assert!(glob_regex("{a").is_err());
    }
}
