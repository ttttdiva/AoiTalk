//! `build_native_runtime._check_web`: the entry document and the chunk
//! graph served on both `/` and `/at/`.
//!
//! Start tags are found as `html.parser.HTMLParser` (Python 3.12, with
//! `convert_charrefs=True`) finds them after `feed` and `close`: comments,
//! declarations, processing instructions, marked sections and the text of
//! `script`/`style` hide markup, and malformed tags degrade to text the same
//! way. Attribute values are decoded as `html.unescape` decodes them.

use std::collections::BTreeSet;
use std::path::Path;

use super::Rejection;
use super::pytables::{HTML5, INVALID_CHARREFS, INVALID_CODEPOINTS};
use super::settings::Settings;
use super::text::{isspace, isword, json_string, read_text, strip};

/// One start tag: lower-case name and attributes in document order.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StartTag {
    pub name: String,
    pub attrs: Vec<(String, Option<String>)>,
}

impl StartTag {
    /// `dict(attrs).get(name)`: the last occurrence wins.
    pub fn get(&self, name: &str) -> Option<&Option<String>> {
        self.attrs
            .iter()
            .rev()
            .find(|(k, _)| k == name)
            .map(|(_, v)| v)
    }
}

/// Python's int conversion refuses more than 4300 decimal digits.
const INT_MAX_STR_DIGITS: usize = 4300;

fn uncaught(kind: &str) -> Rejection {
    Rejection::Uncaught(kind.to_string())
}

struct Parser<'a> {
    s: &'a [char],
    cdata: Option<&'static str>,
}

fn starts(s: &[char], at: usize, prefix: &str) -> bool {
    s.get(at..).is_some_and(|rest| {
        let mut chars = rest.iter();
        prefix.chars().all(|c| chars.next() == Some(&c))
    })
}

/// One `attrfind_tolerant` match: where the name ends, the value span and
/// where the match ends.
struct Attribute {
    name_end: usize,
    value: Option<(usize, usize)>,
    end: usize,
}

fn find(s: &[char], c: char, from: usize) -> Option<usize> {
    s.get(from..)?
        .iter()
        .position(|x| *x == c)
        .map(|p| p + from)
}

fn skip_space(s: &[char], mut at: usize) -> usize {
    while at < s.len() && isspace(s[at]) {
        at += 1;
    }
    at
}

/// Characters `re.IGNORECASE` matches for an ASCII letter of `script`/`style`.
fn ignorecase(c: char, letter: char) -> bool {
    c.eq_ignore_ascii_case(&letter)
        || (letter == 's' && c == '\u{17f}')
        || (letter == 'i' && matches!(c, '\u{130}' | '\u{131}'))
}

impl Parser<'_> {
    fn n(&self) -> usize {
        self.s.len()
    }

    /// `interesting` of the CDATA mode: `</\s*script\s*>` with `re.I`.
    fn cdata_end(&self, from: usize, elem: &str) -> Option<usize> {
        let s = self.s;
        let mut at = from;
        while let Some(p) = find(s, '<', at) {
            if s.get(p + 1) == Some(&'/') {
                let mut q = skip_space(s, p + 2);
                let mut matched = true;
                for letter in elem.chars() {
                    if q < s.len() && ignorecase(s[q], letter) {
                        q += 1;
                    } else {
                        matched = false;
                        break;
                    }
                }
                if matched {
                    q = skip_space(s, q);
                    if s.get(q) == Some(&'>') {
                        return Some(p);
                    }
                }
            }
            at = p + 1;
        }
        None
    }

    /// `--\s*>` searched from `from`; returns the end of the match.
    fn comment_close(&self, from: usize) -> Option<usize> {
        let s = self.s;
        let mut p = from;
        while p + 1 < s.len() {
            if s[p] == '-' && s[p + 1] == '-' {
                let q = skip_space(s, p + 2);
                if s.get(q) == Some(&'>') {
                    return Some(q + 1);
                }
            }
            p += 1;
        }
        None
    }

    /// `]\s*]\s*>` (`double`) or `]\s*>` searched from `from`.
    fn section_close(&self, from: usize, double: bool) -> Option<usize> {
        let s = self.s;
        for p in from..s.len() {
            if s[p] != ']' {
                continue;
            }
            let mut q = skip_space(s, p + 1);
            if double {
                if s.get(q) != Some(&']') {
                    continue;
                }
                q = skip_space(s, q + 1);
            }
            if s.get(q) == Some(&'>') {
                return Some(q + 1);
            }
        }
        None
    }

    fn after_gt(&self, from: usize) -> isize {
        find(self.s, '>', from).map_or(-1, |p| (p + 1) as isize)
    }

    /// `parse_endtag`: the tag always ends at the first `>`; only a matching
    /// `</script>`/`</style>` leaves the CDATA mode.
    fn parse_endtag(&mut self, i: usize) -> isize {
        let s = self.s;
        let Some(gt) = find(s, '>', i + 1) else {
            return -1;
        };
        // endtagfind: `</\s*([a-zA-Z][-.a-zA-Z0-9:_]*)\s*>`
        let start = skip_space(s, i + 2);
        if s.get(start).is_some_and(|c| c.is_ascii_alphabetic()) {
            let mut end = start + 1;
            while end < s.len()
                && (s[end].is_ascii_alphanumeric() || matches!(s[end], '-' | '.' | ':' | '_'))
            {
                end += 1;
            }
            if skip_space(s, end) == gt {
                let name: String = s[start..end].iter().collect::<String>().to_lowercase();
                if self.cdata.is_none_or(|elem| elem == name) {
                    self.cdata = None;
                }
            }
        }
        (gt + 1) as isize
    }

    fn parse_marked_section(&self, i: usize) -> Result<isize, Rejection> {
        let s = self.s;
        let at = i + 3;
        if at == s.len() {
            return Ok(-1);
        }
        // `_declname_match`: `[a-zA-Z][-_.a-zA-Z0-9]*\s*`
        if !s[at].is_ascii_alphabetic() {
            return Err(uncaught("AssertionError"));
        }
        let mut end = at + 1;
        while end < s.len() && (s[end].is_ascii_alphanumeric() || matches!(s[end], '-' | '_' | '.'))
        {
            end += 1;
        }
        let name: String = s[at..end].iter().collect::<String>().to_lowercase();
        if skip_space(s, end) == s.len() {
            return Ok(-1);
        }
        let close = match name.as_str() {
            "temp" | "cdata" | "ignore" | "include" | "rcdata" => self.section_close(at, true),
            "if" | "else" | "endif" => self.section_close(at, false),
            _ => return Err(uncaught("AssertionError")),
        };
        Ok(close.map_or(-1, |end| end as isize))
    }

    fn parse_declaration(&self, i: usize) -> Result<isize, Rejection> {
        let s = self.s;
        if starts(s, i, "<![") {
            return self.parse_marked_section(i);
        }
        let doctype = s.len() >= i + 9
            && s[i..i + 9]
                .iter()
                .zip("<!doctype".chars())
                .all(|(c, d)| c.eq_ignore_ascii_case(&d));
        Ok(self.after_gt(if doctype { i + 9 } else { i + 2 }))
    }

    /// One attribute of `attrfind_tolerant` at `k`; `None` if it does not
    /// match.
    fn attribute(&self, k: usize) -> Option<Attribute> {
        let s = self.s;
        let n = s.len();
        let before = *s.get(k.checked_sub(1)?)?;
        if !(matches!(before, '\'' | '"' | '/') || isspace(before)) {
            return None;
        }
        let first = *s.get(k)?;
        if isspace(first) || matches!(first, '/' | '>') {
            return None;
        }
        let mut name_end = k + 1;
        while name_end < n && !(isspace(s[name_end]) || matches!(s[name_end], '/' | '=' | '>')) {
            name_end += 1;
        }
        let value = self.value(name_end);
        let mut end = value.map_or(name_end, |(_, v_end)| v_end);
        while end < n && (isspace(s[end]) || (s[end] == '/' && s.get(end + 1) != Some(&'>'))) {
            end += 1;
        }
        Some(Attribute {
            name_end,
            value,
            end,
        })
    }

    /// `\s*=+\s*('[^']*'|"[^"]*"|(?!['"])[^>\s]*)` with its backtracking.
    fn value(&self, from: usize) -> Option<(usize, usize)> {
        let s = self.s;
        let n = s.len();
        let equals = skip_space(s, from);
        if s.get(equals) != Some(&'=') {
            return None;
        }
        let mut last = equals;
        while last < n && s[last] == '=' {
            last += 1;
        }
        for eq_end in (equals + 1..=last).rev() {
            let ws_end = skip_space(s, eq_end);
            for start in (eq_end..=ws_end).rev() {
                let end = match s.get(start) {
                    Some(&q) if q == '\'' || q == '"' => find(s, q, start + 1).map(|p| p + 1),
                    _ => {
                        let mut end = start;
                        while end < n && s[end] != '>' && !isspace(s[end]) {
                            end += 1;
                        }
                        Some(end)
                    }
                };
                if let Some(end) = end {
                    return Some((start, end));
                }
            }
        }
        None
    }

    /// `locatestarttagend_tolerant` followed by `check_for_whole_start_tag`.
    fn whole_start_tag(&self, i: usize) -> isize {
        let s = self.s;
        let n = s.len();
        let mut j = i + 2;
        while j < n && !matches!(s[j], '\t' | '\n' | '\r' | '\u{c}' | ' ' | '/' | '>' | '\0') {
            j += 1;
        }
        while j < n && (isspace(s[j]) || s[j] == '/') {
            j += 1;
        }
        // The value's optional trailing `\s*` is covered by `(?:\s|/(?!>))*`,
        // so each attribute ends where `attrfind_tolerant` ends it.
        while let Some(attribute) = self.attribute(j) {
            j = attribute.end;
        }
        j = skip_space(s, j);
        match s.get(j) {
            Some('>') => (j + 1) as isize,
            Some('/') => {
                if starts(s, j, "/>") {
                    (j + 2) as isize
                } else {
                    -1
                }
            }
            None => -1,
            Some(c) if c.is_ascii_alphabetic() || *c == '=' => -1,
            Some(_) => j as isize,
        }
    }

    fn parse_starttag(
        &mut self,
        i: usize,
        on_tag: &mut dyn FnMut(&StartTag) -> Result<(), Rejection>,
    ) -> Result<isize, Rejection> {
        let s = self.s;
        let n = s.len();
        let endpos = self.whole_start_tag(i);
        if endpos < 0 {
            return Ok(endpos);
        }
        let endpos = endpos as usize;
        // tagfind_tolerant: `([a-zA-Z][^\t\n\r\f />\x00]*)(?:\s|/(?!>))*`
        let mut k = i + 2;
        while k < n && !matches!(s[k], '\t' | '\n' | '\r' | '\u{c}' | ' ' | '/' | '>' | '\0') {
            k += 1;
        }
        let name = s[i + 1..k].iter().collect::<String>().to_lowercase();
        while k < n && (isspace(s[k]) || (s[k] == '/' && s.get(k + 1) != Some(&'>'))) {
            k += 1;
        }
        let mut attrs = Vec::new();
        while k < endpos {
            let Some(Attribute {
                name_end,
                value,
                end,
            }) = self.attribute(k)
            else {
                break;
            };
            let attr_name = s[k..name_end].iter().collect::<String>().to_lowercase();
            let value = match value {
                None => None,
                Some((start, stop)) => {
                    let mut raw = &s[start..stop];
                    if raw.len() >= 2
                        && matches!(raw[0], '\'' | '"')
                        && raw[raw.len() - 1] == raw[0]
                    {
                        raw = &raw[1..raw.len() - 1];
                    } else if raw.len() == 1 && matches!(raw[0], '\'' | '"') {
                        raw = &[];
                    }
                    let text: String = raw.iter().collect();
                    Some(if text.is_empty() {
                        text
                    } else {
                        unescape(&text)?
                    })
                }
            };
            attrs.push((attr_name, value));
            k = end;
        }
        let rest: String = s[k.min(endpos)..endpos].iter().collect();
        let end = strip(&rest);
        if end != ">" && end != "/>" {
            return Ok(endpos as isize);
        }
        let tag = StartTag { name, attrs };
        on_tag(&tag)?;
        if !end.ends_with("/>") {
            self.cdata = match tag.name.as_str() {
                "script" => Some("script"),
                "style" => Some("style"),
                _ => None,
            };
        }
        Ok(endpos as isize)
    }

    /// `feed(document)` then `close()`.
    fn run(
        &mut self,
        on_tag: &mut dyn FnMut(&StartTag) -> Result<(), Rejection>,
    ) -> Result<(), Rejection> {
        let s = self.s;
        let n = self.n();
        let mut i = 0usize;
        while i < n {
            let next = match self.cdata {
                None => find(s, '<', i),
                Some(elem) => self.cdata_end(i, elem),
            };
            let Some(j) = next else {
                break;
            };
            i = j;
            let k = if s.get(i + 1).is_some_and(|c| c.is_ascii_alphabetic()) {
                self.parse_starttag(i, on_tag)?
            } else if starts(s, i, "</") {
                self.parse_endtag(i)
            } else if starts(s, i, "<!--") {
                self.comment_close(i + 4).map_or(-1, |end| end as isize)
            } else if starts(s, i, "<?") {
                self.after_gt(i + 2)
            } else if starts(s, i, "<!") {
                self.parse_declaration(i)?
            } else if i + 1 < n {
                (i + 1) as isize
            } else {
                break;
            };
            i = if k < 0 {
                // close(): an unfinished construct is text up to `>` or `<`.
                match find(s, '>', i + 1) {
                    Some(gt) => gt + 1,
                    None => find(s, '<', i + 1).unwrap_or(i + 1),
                }
            } else {
                k as usize
            };
        }
        Ok(())
    }
}

/// Start tags of `document` in order; `on_tag` may stop the parse.
pub fn start_tags(
    document: &str,
    mut on_tag: impl FnMut(&StartTag) -> Result<(), Rejection>,
) -> Result<(), Rejection> {
    let chars: Vec<char> = document.chars().collect();
    Parser {
        s: &chars,
        cdata: None,
    }
    .run(&mut on_tag)
}

fn charref(number: u64) -> String {
    let code = u32::try_from(number).unwrap_or(u32::MAX);
    if let Ok(index) = INVALID_CHARREFS.binary_search_by_key(&code, |&(c, _)| c) {
        return INVALID_CHARREFS[index].1.to_string();
    }
    if (0xd800..=0xdfff).contains(&code) || code > 0x10ffff {
        return "\u{fffd}".to_string();
    }
    if INVALID_CODEPOINTS
        .iter()
        .any(|&(low, high)| (low..=high).contains(&code))
    {
        return String::new();
    }
    char::from_u32(code).map_or_else(|| "\u{fffd}".to_string(), String::from)
}

fn entity(name: &str) -> Option<&'static str> {
    HTML5
        .binary_search_by(|(key, _)| key.cmp(&name))
        .ok()
        .map(|index| HTML5[index].1)
}

/// `html.unescape`.
pub fn unescape(text: &str) -> Result<String, Rejection> {
    if !text.contains('&') {
        return Ok(text.to_string());
    }
    let s: Vec<char> = text.chars().collect();
    let n = s.len();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < n {
        if s[i] != '&' {
            out.push(s[i]);
            i += 1;
            continue;
        }
        let j = i + 1;
        if s.get(j) == Some(&'#') {
            let hex = matches!(s.get(j + 1), Some('x' | 'X'));
            let start = if hex { j + 2 } else { j + 1 };
            let mut end = start;
            while end < n
                && (if hex {
                    s[end].is_ascii_hexdigit()
                } else {
                    s[end].is_ascii_digit()
                })
            {
                end += 1;
            }
            if end == start {
                out.push('&');
                i += 1;
                continue;
            }
            let digits: String = s[start..end].iter().collect();
            if !hex && digits.len() > INT_MAX_STR_DIGITS {
                return Err(Rejection::Caught("ValueError".to_string()));
            }
            let radix = if hex { 16 } else { 10 };
            let significant = digits.trim_start_matches('0');
            let number = if significant.is_empty() {
                0
            } else {
                u64::from_str_radix(significant, radix).unwrap_or(u64::MAX)
            };
            out.push_str(&charref(number));
            i = if s.get(end) == Some(&';') {
                end + 1
            } else {
                end
            };
            continue;
        }
        // `[^\t\n\f <&#;]{1,32};?`
        let mut end = j;
        while end < n
            && end - j < 32
            && !matches!(s[end], '\t' | '\n' | '\u{c}' | ' ' | '<' | '&' | '#' | ';')
        {
            end += 1;
        }
        if end == j {
            out.push('&');
            i += 1;
            continue;
        }
        if s.get(end) == Some(&';') {
            end += 1;
        }
        let name: String = s[j..end].iter().collect();
        if let Some(value) = entity(&name) {
            out.push_str(value);
        } else {
            let chars: Vec<char> = name.chars().collect();
            let mut replaced = false;
            for x in (2..chars.len()).rev() {
                let prefix: String = chars[..x].iter().collect();
                if let Some(value) = entity(&prefix) {
                    out.push_str(value);
                    out.extend(&chars[x..]);
                    replaced = true;
                    break;
                }
            }
            if !replaced {
                out.push('&');
                out.push_str(&name);
            }
        }
        i = end;
    }
    Ok(out)
}

/// `ASSET_REFERENCE.findall(source)`:
/// `["']((?:\./|assets/)[\w./-]+\.(?:css|js|wasm))["']`.
pub fn asset_references(source: &str) -> Vec<String> {
    let s: Vec<char> = source.chars().collect();
    let class = |c: char| isword(c) || matches!(c, '.' | '/' | '-');
    let mut found = Vec::new();
    let mut i = 0;
    while i < s.len() {
        if matches!(s[i], '"' | '\'') {
            let j = i + 1;
            let prefix = if starts(&s, j, "./") {
                Some(2)
            } else if starts(&s, j, "assets/") {
                Some(7)
            } else {
                None
            };
            if let Some(prefix) = prefix {
                let mut k = j;
                while k < s.len() && class(s[k]) {
                    k += 1;
                }
                if k < s.len() && matches!(s[k], '"' | '\'') {
                    let reference: String = s[j..k].iter().collect();
                    let body = &reference[prefix..];
                    let named = [".css", ".js", ".wasm"]
                        .iter()
                        .any(|ext| body.len() > ext.len() && body.ends_with(ext));
                    if named {
                        found.push(reference);
                        i = k + 1;
                        continue;
                    }
                }
            }
        }
        i += 1;
    }
    found
}

fn build(message: &str) -> Rejection {
    Rejection::Build(message.to_string())
}

fn read(path: &Path) -> Result<String, Rejection> {
    read_text(std::fs::read(path)?).map_err(|_| Rejection::Caught("UnicodeDecodeError".to_string()))
}

/// `_check_web(client, files, settings)`; `files` are the inventory keys
/// relative to `client.parent`, in inventory order.
pub fn check_web(client: &Path, files: &[String], settings: &Settings) -> Result<(), Rejection> {
    let known: BTreeSet<&str> = files.iter().map(String::as_str).collect();
    let require = |path: &str| -> Result<(), Rejection> {
        if known.contains(format!("client/{path}").as_str()) {
            Ok(())
        } else {
            Err(Rejection::Build(format!(
                "Web ビルドに参照先がありません。{path}"
            )))
        }
    };
    require("index.html")?;
    let mut entries: [(&str, Vec<String>); 3] = [
        ("icon", Vec::new()),
        ("stylesheet", Vec::new()),
        ("module", Vec::new()),
    ];
    start_tags(&read(&client.join("index.html"))?, |tag| {
        if tag.name == "base" {
            return Err(build("配信パスを上書きする base 要素があります。"));
        }
        if tag.name == "script" {
            if tag.get("type") != Some(&Some("module".to_string())) {
                return Err(build("Web にはモジュール形式のエントリが必要です。"));
            }
            let src = tag.get("src").cloned().flatten().unwrap_or_default();
            entries[2].1.push(src);
        }
        if tag.name == "link"
            && let Some(Some(rel)) = tag.get("rel")
        {
            let href = tag.get("href").cloned().flatten().unwrap_or_default();
            match rel.as_str() {
                "icon" => entries[0].1.push(href),
                "stylesheet" => entries[1].1.push(href),
                _ => {}
            }
        }
        Ok(())
    })?;
    for (kind, refs) in &entries {
        if refs.is_empty() {
            return Err(Rejection::Build(format!(
                "Web に必要な参照がありません。{kind}"
            )));
        }
        for reference in refs {
            let valid = if *kind == "icon" {
                reference == "./aoitalk.svg"
            } else {
                let suffix = if *kind == "module" { ".js" } else { ".css" };
                reference.starts_with("./assets/") && reference.ends_with(suffix)
            };
            if !valid {
                return Err(build("Web のエントリはビルドした相対 URL に限ります。"));
            }
            require(&reference[2..])?;
        }
    }
    let mut unchecked: Vec<&str> = settings
        .branding
        .iter()
        .map(|(_, v)| v.as_str())
        .filter(|v| !v.is_empty())
        .collect();
    unchecked.sort_unstable();
    unchecked.dedup();
    let root = client.parent().unwrap_or(client);
    for path in files {
        if !path.starts_with("client/assets/") {
            continue;
        }
        let name = path.rsplit('/').next().unwrap_or(path);
        if settings.profile == "enterprise" && name.starts_with("personal-") {
            return Err(build("Enterprise に個人専用の画面が含まれています。"));
        }
        if !path.ends_with(".js") {
            continue;
        }
        let source = read(&root.join(path))?;
        for reference in asset_references(&source) {
            if reference
                .rsplit('/')
                .next()
                .is_some_and(|name| name.ends_with("_bg.js"))
            {
                continue; // wasm-bindgen import module name, not a file
            }
            match reference.strip_prefix("./") {
                Some(rest) => require(&format!("assets/{rest}"))?,
                None => require(&reference)?,
            }
        }
        unchecked.retain(|value| {
            let mut plain = String::new();
            json_string(&mut plain, value, false);
            let mut ascii = String::new();
            json_string(&mut ascii, value, true);
            !source.contains(&plain[1..plain.len() - 1])
                && !source.contains(&ascii[1..ascii.len() - 1])
        });
    }
    if !unchecked.is_empty() {
        return Err(build(
            "Web 成果物に Gateway の指定したブランド設定が反映されていません。",
        ));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tags(document: &str) -> Vec<StartTag> {
        let mut found = Vec::new();
        start_tags(document, |tag| {
            found.push(tag.clone());
            Ok(())
        })
        .unwrap();
        found
    }

    #[test]
    fn finds_start_tags_like_html_parser() {
        let found = tags("<!-- <a> --><B C=d e='f' g h=\"&amp;\"/><script>x<p></script ><p>");
        let names: Vec<&str> = found.iter().map(|t| t.name.as_str()).collect();
        assert_eq!(names, ["b", "script", "p"]);
        assert_eq!(
            found[0].attrs,
            [
                ("c".to_string(), Some("d".to_string())),
                ("e".to_string(), Some("f".to_string())),
                ("g".to_string(), None),
                ("h".to_string(), Some("&".to_string())),
            ]
        );
        // An unclosed quote makes the tag text up to the next `>`.
        assert_eq!(tags("<p a='x><base>")[0].name, "base");
        assert!(tags("<!-- <base>").is_empty());
        assert_eq!(
            tags("<script></scr\u{130}pt><base></script><i>")[1].name,
            "i"
        );
    }

    #[test]
    fn unescape_follows_python() {
        assert_eq!(
            unescape("&period;/a&#x2e;b&#46c&ampx&#128;&#0;&notit;").unwrap(),
            "./a.b.c&x\u{20ac}\u{fffd}¬it;"
        );
        assert_eq!(
            unescape("&#xD800;&#1114112;&#11;&unknown;").unwrap(),
            "\u{fffd}\u{fffd}&unknown;"
        );
        assert!(unescape(&format!("&#{};", "9".repeat(4301))).is_err());
    }

    #[test]
    fn asset_references_follow_the_python_pattern() {
        assert_eq!(
            asset_references(
                "f('./a.js');g(\"assets/b.css\");h('./.js');i('./c.wasm\");j('./\u{24b6}.js'./d.js')"
            ),
            ["./a.js", "assets/b.css", "./c.wasm", "./d.js"]
        );
    }
}
