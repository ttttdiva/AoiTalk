//! Reader of `.env` bindings with the grammar of python-dotenv 1.2's
//! `dotenv_values(path, interpolate=False)` (`dotenv/parser.py`).
//!
//! The launcher uses only the two public profile selectors; every other value
//! is skipped and never enters the launcher's process environment.

use std::collections::HashMap;

struct Reader {
    chars: Vec<char>,
    pos: usize,
}

/// A grammar error: python-dotenv skips the rest of the line.
struct Error;

fn inline_space(c: char) -> bool {
    c.is_whitespace() && c != '\r' && c != '\n'
}

impl Reader {
    fn new(text: &str) -> Self {
        let text = text.strip_prefix('\u{feff}').unwrap_or(text);
        Self {
            chars: text.chars().collect(),
            pos: 0,
        }
    }

    fn peek(&self) -> Option<char> {
        self.chars.get(self.pos).copied()
    }

    fn has_next(&self) -> bool {
        self.pos < self.chars.len()
    }

    fn skip_while(&mut self, f: impl Fn(char) -> bool) -> String {
        let start = self.pos;
        while self.peek().is_some_and(&f) {
            self.pos += 1;
        }
        self.chars[start..self.pos].iter().collect()
    }

    /// `(?:export[^\S\r\n]+)?`
    fn export(&mut self) {
        let word: Vec<char> = "export".chars().collect();
        let end = self.pos + word.len();
        if self.chars.get(self.pos..end) == Some(&word[..])
            && self.chars.get(end).is_some_and(|c| inline_space(*c))
        {
            self.pos = end;
            self.skip_while(inline_space);
        }
    }

    fn key(&mut self) -> Result<Option<String>, Error> {
        match self.peek() {
            Some('#') => Ok(None),
            Some('\'') => {
                // '([^']+)'
                let start = self.pos + 1;
                let close = self.chars[start..]
                    .iter()
                    .position(|c| *c == '\'')
                    .ok_or(Error)?;
                if close == 0 {
                    return Err(Error);
                }
                self.pos = start + close + 1;
                Ok(Some(self.chars[start..start + close].iter().collect()))
            }
            _ => {
                // ([^=\#\s]+)
                let key = self.skip_while(|c| c != '=' && c != '#' && !c.is_whitespace());
                if key.is_empty() {
                    return Err(Error);
                }
                Ok(Some(key))
            }
        }
    }

    /// `Q((?:\\.|[^Q\\])*)Q` (DOTALL): a backslash always escapes the next
    /// character, so the first quote that is not escaped closes the value.
    fn quoted(&mut self, quote: char) -> Result<String, Error> {
        let start = self.pos + 1;
        let mut i = start;
        let close = loop {
            match self.chars.get(i) {
                None => return Err(Error),
                Some('\\') if i + 1 < self.chars.len() => i += 2,
                Some('\\') => return Err(Error),
                Some(c) if *c == quote => break i,
                Some(_) => i += 1,
            }
        };
        self.pos = close + 1;
        Ok(self.chars[start..close].iter().collect())
    }

    fn value(&mut self) -> Result<String, Error> {
        match self.peek() {
            Some('\'') => Ok(decode(&self.quoted('\'')?, "\\'")),
            Some('"') => Ok(decode(&self.quoted('"')?, "\\'\"abfnrtv")),
            None | Some('\n' | '\r') => Ok(String::new()),
            Some(_) => {
                let part = self.skip_while(|c| c != '\r' && c != '\n');
                Ok(strip_comment(&part).trim_end().to_string())
            }
        }
    }

    /// `[^\S\r\n]*(?:\r\n|\n|\r|$)`
    fn end_of_line(&mut self) -> Result<(), Error> {
        self.skip_while(inline_space);
        match self.peek() {
            None => Ok(()),
            Some('\r') => {
                self.pos += 1;
                if self.peek() == Some('\n') {
                    self.pos += 1;
                }
                Ok(())
            }
            Some('\n') => {
                self.pos += 1;
                Ok(())
            }
            Some(_) => Err(Error),
        }
    }

    /// `[^\r\n]*(?:\r|\n|\r\n)?`
    fn rest_of_line(&mut self) {
        self.skip_while(|c| c != '\r' && c != '\n');
        if matches!(self.peek(), Some('\r' | '\n')) {
            self.pos += 1;
        }
    }

    fn binding(&mut self) -> Result<Option<(String, Option<String>)>, Error> {
        self.skip_while(char::is_whitespace);
        if !self.has_next() {
            return Ok(None);
        }
        self.export();
        let key = self.key()?;
        self.skip_while(inline_space);
        let value = if self.peek() == Some('=') {
            self.pos += 1;
            let spaced = !self.skip_while(inline_space).is_empty();
            // `KEY= # comment` is empty; `KEY=#value` keeps the `#`.
            if spaced && self.peek() == Some('#') {
                Some(String::new())
            } else {
                Some(self.value()?)
            }
        } else {
            None
        };
        // (?:[^\S\r\n]*#[^\r\n]*)?
        let mark = self.pos;
        self.skip_while(inline_space);
        if self.peek() == Some('#') {
            self.skip_while(|c| c != '\r' && c != '\n');
        } else {
            self.pos = mark;
        }
        self.end_of_line()?;
        Ok(key.map(|k| (k, value)))
    }
}

/// `re.sub(r"\s+#.*", "", part)` on one line.
fn strip_comment(part: &str) -> &str {
    let chars: Vec<(usize, char)> = part.char_indices().collect();
    for (i, (offset, c)) in chars.iter().enumerate() {
        if c.is_whitespace() {
            let mut j = i;
            while j < chars.len() && chars[j].1.is_whitespace() {
                j += 1;
            }
            if j < chars.len() && chars[j].1 == '#' {
                return &part[..*offset];
            }
        }
    }
    part
}

/// `codecs.decode(m, "unicode-escape")` for the escapes python-dotenv allows.
fn decode(value: &str, escapes: &str) -> String {
    let mut out = String::with_capacity(value.len());
    let mut chars = value.chars().peekable();
    while let Some(c) = chars.next() {
        if c == '\\'
            && let Some(&next) = chars.peek()
            && (next == '\\' || escapes.contains(next))
        {
            chars.next();
            out.push(match next {
                'a' => '\u{7}',
                'b' => '\u{8}',
                'f' => '\u{c}',
                'n' => '\n',
                'r' => '\r',
                't' => '\t',
                'v' => '\u{b}',
                other => other,
            });
            continue;
        }
        out.push(c);
    }
    out
}

/// Every binding; a later one overrides an earlier one. `None` is a key
/// without `=`.
pub fn values(text: &str) -> HashMap<String, Option<String>> {
    let mut reader = Reader::new(text);
    let mut out = HashMap::new();
    while reader.has_next() {
        match reader.binding() {
            Ok(Some((key, value))) => {
                out.insert(key, value);
            }
            Ok(None) => {}
            Err(Error) => reader.rest_of_line(),
        }
    }
    out
}
