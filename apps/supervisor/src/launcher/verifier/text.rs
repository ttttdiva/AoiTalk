//! Python `str` predicates the builder relies on, from the generated tables
//! of the interpreter that builds generations (`pytables.rs`).

use super::pytables::{ALNUM, CASEFOLD, SPACE};

/// `str.isspace()` (and `\s` of a `str` pattern in `re`).
pub fn isspace(c: char) -> bool {
    SPACE.binary_search(&(c as u32)).is_ok()
}

/// `str.isalnum()` for one character.
pub fn isalnum(c: char) -> bool {
    if c.is_ascii() {
        return c.is_ascii_alphanumeric();
    }
    let code = c as u32;
    ALNUM
        .binary_search_by(|&(low, high)| {
            if high < code {
                std::cmp::Ordering::Less
            } else if low > code {
                std::cmp::Ordering::Greater
            } else {
                std::cmp::Ordering::Equal
            }
        })
        .is_ok()
}

/// `\w` of a `str` pattern in `re`.
pub fn isword(c: char) -> bool {
    c == '_' || isalnum(c)
}

/// `str.strip()` without arguments.
pub fn strip(value: &str) -> &str {
    value.trim_matches(isspace)
}

/// `str.casefold()`.
pub fn casefold(value: &str) -> String {
    let mut out = String::with_capacity(value.len());
    for c in value.chars() {
        match CASEFOLD.binary_search_by_key(&(c as u32), |&(code, _)| code) {
            Ok(index) => out.push_str(CASEFOLD[index].1),
            Err(_) => out.push(c),
        }
    }
    out
}

/// The body of `json.dumps(value)` (`ensure_ascii`) or
/// `json.dumps(value, ensure_ascii=False)`, with the surrounding quotes.
pub fn json_string(out: &mut String, value: &str, ensure_ascii: bool) {
    out.push('"');
    for c in value.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 || (ensure_ascii && !(' '..='~').contains(&c)) => {
                let mut units = [0u16; 2];
                for unit in c.encode_utf16(&mut units) {
                    out.push_str(&format!("\\u{unit:04x}"));
                }
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

/// Text read with `Path.read_text(encoding="utf-8")`: universal newlines.
pub fn read_text(raw: Vec<u8>) -> Result<String, std::string::FromUtf8Error> {
    let text = String::from_utf8(raw)?;
    if !text.contains('\r') {
        return Ok(text);
    }
    Ok(text.replace("\r\n", "\n").replace('\r', "\n"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn predicates_follow_python() {
        // `\x1c`..`\x1f` are whitespace for Python, not for Rust.
        assert!(isspace('\u{1c}') && isspace('\u{85}') && isspace('\u{3000}'));
        assert!(!isspace('\u{200b}'));
        assert_eq!(strip("\u{1f} a\u{2028}"), "a");
        assert!(isword('ラ') && isword('_') && isword('²'));
        // Other_Alphabetic marks and symbols are not `\w` in Python.
        assert!(!isword('\u{345}') && !isword('\u{24b6}'));
        assert_eq!(casefold("A.ENV\u{17f}ß"), "a.envsss");
    }

    #[test]
    fn json_strings_follow_both_python_modes() {
        let mut out = String::new();
        json_string(&mut out, "\"\\\u{1}\u{7f}作😀", false);
        assert_eq!(out, "\"\\\"\\\\\\u0001\u{7f}作😀\"");
        out.clear();
        json_string(&mut out, "\u{7f}作😀", true);
        assert_eq!(out, "\"\\u007f\\u4f5c\\ud83d\\ude00\"");
    }

    #[test]
    fn read_text_translates_newlines() {
        assert_eq!(read_text(b"a\r\nb\rc".to_vec()).unwrap(), "a\nb\nc");
        assert!(read_text(vec![0xff]).is_err());
    }
}
