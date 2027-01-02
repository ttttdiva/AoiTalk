//! `build_native_runtime._canonical` / `_digest` and Python `==` on decoded
//! JSON.
//!
//! `json.loads` also accepts `NaN`/`Infinity`, lone surrogate escapes,
//! integers beyond 64 bits and nesting deeper than 128 levels; `serde_json`
//! rejects them. Such a management file is refused here ("読み取れません"),
//! which is stricter than Python and never accepts more.

use std::fmt::Write;

use serde_json::{Number, Value};
use sha2::{Digest, Sha256};

use super::text::json_string;

/// `json.loads(text)`.
pub fn loads(text: &str) -> serde_json::Result<Value> {
    serde_json::from_str(&python_numbers(text))
}

/// Python reads the literal `-0` as the integer 0 and `serde_json` as the
/// float -0.0, so a `-0` token outside strings loses its sign before
/// parsing (`-0.0` and `-0e0` stay floats in both).
pub fn python_numbers(text: &str) -> std::borrow::Cow<'_, str> {
    let bytes = text.as_bytes();
    let mut kept = String::with_capacity(text.len());
    let mut copied = 0;
    let mut in_string = false;
    let mut index = 0;
    while index < bytes.len() {
        let byte = bytes[index];
        if in_string {
            match byte {
                b'\\' => index += 1,
                b'"' => in_string = false,
                _ => {}
            }
        } else if byte == b'"' {
            in_string = true;
        } else if byte == b'-'
            && bytes.get(index + 1) == Some(&b'0')
            && !matches!(bytes.get(index + 2), Some(b'0'..=b'9' | b'.' | b'e' | b'E'))
        {
            kept.push_str(&text[copied..index]);
            copied = index + 1;
        }
        index += 1;
    }
    if copied == 0 {
        return std::borrow::Cow::Borrowed(text);
    }
    kept.push_str(&text[copied..]);
    std::borrow::Cow::Owned(kept)
}

/// `json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`.
pub fn canonical(value: &Value) -> String {
    let mut out = String::new();
    write_value(&mut out, value);
    out
}

fn write_value(out: &mut String, value: &Value) {
    match value {
        Value::Null => out.push_str("null"),
        Value::Bool(true) => out.push_str("true"),
        Value::Bool(false) => out.push_str("false"),
        Value::Number(number) => write_number(out, number),
        Value::String(text) => json_string(out, text, false),
        Value::Array(items) => {
            out.push('[');
            for (index, item) in items.iter().enumerate() {
                if index > 0 {
                    out.push(',');
                }
                write_value(out, item);
            }
            out.push(']');
        }
        Value::Object(map) => {
            // Python sorts by code point, which is UTF-8 byte order.
            let mut keys: Vec<&String> = map.keys().collect();
            keys.sort();
            out.push('{');
            for (index, key) in keys.into_iter().enumerate() {
                if index > 0 {
                    out.push(',');
                }
                json_string(out, key, false);
                out.push(':');
                write_value(out, &map[key]);
            }
            out.push('}');
        }
    }
}

fn write_number(out: &mut String, number: &Number) {
    if let Some(value) = number.as_i64() {
        let _ = write!(out, "{value}");
    } else if let Some(value) = number.as_u64() {
        let _ = write!(out, "{value}");
    } else if let Some(value) = number.as_f64() {
        out.push_str(&float_repr(value));
    }
}

/// `float.__repr__` of a finite value.
pub fn float_repr(value: f64) -> String {
    if value == 0.0 {
        return if value.is_sign_negative() {
            "-0.0"
        } else {
            "0.0"
        }
        .to_string();
    }
    let sign = if value < 0.0 { "-" } else { "" };
    // `{:e}` is the shortest round-trip form: digits and a decimal exponent.
    let shortest = format!("{:e}", value.abs());
    let (mantissa, exponent) = shortest.split_once('e').unwrap_or((&shortest, "0"));
    let exponent: i32 = exponent.parse().unwrap_or(0);
    let digits: String = mantissa.chars().filter(|c| *c != '.').collect();
    let point = exponent + 1;
    let count = digits.len() as i32;
    if point > -4 && point <= 16 {
        if point <= 0 {
            format!("{sign}0.{}{digits}", "0".repeat((-point) as usize))
        } else if point >= count {
            format!("{sign}{digits}{}.0", "0".repeat((point - count) as usize))
        } else {
            let (whole, fraction) = digits.split_at(point as usize);
            format!("{sign}{whole}.{fraction}")
        }
    } else {
        let (first, rest) = digits.split_at(1);
        let rest = if rest.is_empty() {
            String::new()
        } else {
            format!(".{rest}")
        };
        let mark = if exponent < 0 { '-' } else { '+' };
        format!("{sign}{first}{rest}e{mark}{:02}", exponent.abs())
    }
}

fn hex(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        let _ = write!(out, "{byte:02x}");
    }
    out
}

/// `build_native_runtime._digest`.
pub fn digest(value: &Value) -> String {
    hex(&Sha256::digest(canonical(value).as_bytes()))
}

/// SHA-256 of streamed bytes (`_file_digest`).
pub fn sha256_hex(reader: &mut impl std::io::Read) -> std::io::Result<String> {
    let mut hasher = Sha256::new();
    let mut buffer = vec![0u8; 1 << 16];
    loop {
        let read = reader.read(&mut buffer)?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
    }
    Ok(hex(&hasher.finalize()))
}

#[derive(Clone, Copy)]
enum Numeric {
    Int(i128),
    Float(f64),
}

fn numeric(value: &Value) -> Option<Numeric> {
    match value {
        Value::Bool(flag) => Some(Numeric::Int(i128::from(*flag))),
        Value::Number(number) => Some(if let Some(v) = number.as_i64() {
            Numeric::Int(i128::from(v))
        } else if let Some(v) = number.as_u64() {
            Numeric::Int(i128::from(v))
        } else {
            Numeric::Float(number.as_f64()?)
        }),
        _ => None,
    }
}

fn numeric_eq(a: Numeric, b: Numeric) -> bool {
    match (a, b) {
        (Numeric::Int(x), Numeric::Int(y)) => x == y,
        (Numeric::Float(x), Numeric::Float(y)) => x == y,
        (Numeric::Int(i), Numeric::Float(f)) | (Numeric::Float(f), Numeric::Int(i)) => {
            f.is_finite() && f.fract() == 0.0 && f.abs() < 1.7e38 && f as i128 == i
        }
    }
}

/// Python `==` of two decoded JSON values: `True == 1`, `3002 == 3002.0`.
pub fn py_eq(a: &Value, b: &Value) -> bool {
    match (a, b) {
        (Value::Null, Value::Null) => true,
        (Value::String(x), Value::String(y)) => x == y,
        (Value::Array(x), Value::Array(y)) => {
            x.len() == y.len() && x.iter().zip(y).all(|(v, w)| py_eq(v, w))
        }
        (Value::Object(x), Value::Object(y)) => {
            x.len() == y.len()
                && x.iter()
                    .all(|(key, v)| y.get(key).is_some_and(|w| py_eq(v, w)))
        }
        _ => match (numeric(a), numeric(b)) {
            (Some(x), Some(y)) => numeric_eq(x, y),
            _ => false,
        },
    }
}

/// `dict.get(key) == expected` for an `expected` that is never `None`.
pub fn get_eq(value: Option<&Value>, expected: &Value) -> bool {
    value.is_some_and(|v| py_eq(v, expected))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn negative_zero_integer_is_zero() {
        assert_eq!(
            canonical(&loads("[-0, -0.0, -0e0, \"-0\", -01]").unwrap_or(Value::Null)),
            "null"
        );
        assert_eq!(
            canonical(&loads("[-0, -0.0, -0e0, \"-0\"]").unwrap()),
            "[0,-0.0,-0.0,\"-0\"]"
        );
        assert_eq!(
            canonical(&loads("{\"a\\\"\": -0}").unwrap()),
            "{\"a\\\"\":0}"
        );
    }

    #[test]
    fn floats_use_python_repr() {
        for (value, text) in [
            (1.0, "1.0"),
            (1e16, "1e+16"),
            (1e15, "1000000000000000.0"),
            (1.5e16, "1.5e+16"),
            (0.0001, "0.0001"),
            (0.00001, "1e-05"),
            (1.5e-7, "1.5e-07"),
            (-0.0, "-0.0"),
            (123.456, "123.456"),
            (5e-324, "5e-324"),
            (-2500.0, "-2500.0"),
        ] {
            assert_eq!(float_repr(value), text);
        }
    }

    #[test]
    fn canonical_is_sorted_and_compact() {
        let value = json!({"b": [1, 2.0], "a": {"é": "\u{1}"}, "A": null});
        assert_eq!(
            canonical(&value),
            "{\"A\":null,\"a\":{\"é\":\"\\u0001\"},\"b\":[1,2.0]}"
        );
    }

    #[test]
    fn equality_follows_python() {
        assert!(py_eq(&json!(3002), &json!(3002.0)));
        assert!(py_eq(&json!(true), &json!(1)));
        assert!(!py_eq(&json!("3002"), &json!(3002)));
        assert!(py_eq(&json!({"a": [1, null]}), &json!({"a": [1.0, null]})));
        assert!(!py_eq(&json!({"a": 1}), &json!({"a": 1, "b": 2})));
    }
}
