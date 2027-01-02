//! `urllib.parse.urlsplit` (Python 3.12) for the public branding origins.
//!
//! `Err(ValueError)` is what Python raises for an invalid IPv6 netloc, an
//! NFKC-unsafe host or an invalid port.

use icu_normalizer::ComposingNormalizerBorrowed;

/// The five components of `urlsplit`.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Split {
    pub scheme: String,
    pub netloc: String,
    pub path: String,
    pub query: String,
    pub fragment: String,
}

const SCHEME_EXTRA: &str = "+-.";

/// The `ValueError` of `urlsplit` or `SplitResult.port`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ValueError;

/// `urlsplit(url)` with the default scheme and fragments allowed.
pub fn urlsplit(url: &str) -> Result<Split, ValueError> {
    // `_WHATWG_C0_CONTROL_OR_SPACE` is stripped on the left only, then
    // `_UNSAFE_URL_BYTES_TO_REMOVE` anywhere.
    let url: String = url
        .trim_start_matches(|c: char| c <= ' ')
        .chars()
        .filter(|c| !matches!(c, '\t' | '\r' | '\n'))
        .collect();
    let mut split = Split::default();
    let mut rest = url.as_str();
    if let Some(colon) = url.find(':') {
        let head = &url[..colon];
        if colon > 0
            && head.starts_with(|c: char| c.is_ascii_alphabetic())
            && head
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || SCHEME_EXTRA.contains(c))
        {
            split.scheme = head.to_ascii_lowercase();
            rest = &url[colon + 1..];
        }
    }
    if let Some(after) = rest.strip_prefix("//") {
        let end = after.find(['/', '?', '#']).unwrap_or(after.len());
        split.netloc = after[..end].to_string();
        rest = &after[end..];
        let open = split.netloc.contains('[');
        let close = split.netloc.contains(']');
        if open != close {
            return Err(ValueError);
        }
        if open {
            check_bracketed_netloc(&split.netloc)?;
        }
    }
    if let Some((before, fragment)) = rest.split_once('#') {
        split.fragment = fragment.to_string();
        rest = before;
    }
    if let Some((before, query)) = rest.split_once('?') {
        split.query = query.to_string();
        rest = before;
    }
    split.path = rest.to_string();
    check_netloc(&split.netloc)?;
    Ok(split)
}

/// `_checknetloc`: a host must not gain `/?#@:` under NFKC.
fn check_netloc(netloc: &str) -> Result<(), ValueError> {
    if netloc.is_ascii() {
        return Ok(());
    }
    let reduced: String = netloc
        .chars()
        .filter(|c| !matches!(c, '@' | ':' | '#' | '?'))
        .collect();
    let normalized = ComposingNormalizerBorrowed::new_nfkc().normalize(&reduced);
    if normalized == reduced.as_str() {
        return Ok(());
    }
    if normalized.contains(['/', '?', '#', '@', ':']) {
        return Err(ValueError);
    }
    Ok(())
}

fn after_last_at(netloc: &str) -> &str {
    netloc.rsplit_once('@').map_or(netloc, |(_, host)| host)
}

fn check_bracketed_netloc(netloc: &str) -> Result<(), ValueError> {
    let host_and_port = after_last_at(netloc);
    let hostname = match host_and_port.split_once('[') {
        Some((before, bracketed)) => {
            if !before.is_empty() {
                return Err(ValueError);
            }
            let (hostname, port) = bracketed.split_once(']').unwrap_or((bracketed, ""));
            if !port.is_empty() && !port.starts_with(':') {
                return Err(ValueError);
            }
            hostname
        }
        None => host_and_port
            .split_once(':')
            .map_or(host_and_port, |(h, _)| h),
    };
    check_bracketed_host(hostname)
}

fn check_bracketed_host(hostname: &str) -> Result<(), ValueError> {
    if let Some(future) = hostname.strip_prefix('v') {
        // `\Av[a-fA-F0-9]+\..+\Z`
        let hex = future.len()
            - future
                .trim_start_matches(|c: char| c.is_ascii_hexdigit())
                .len();
        let tail = &future[hex..];
        return match tail.strip_prefix('.') {
            Some(after) if hex > 0 && !after.is_empty() && !after.contains('\n') => Ok(()),
            _ => Err(ValueError),
        };
    }
    // `ipaddress.ip_address`: an IPv4 address is refused in brackets.
    if ipv4(hostname).is_some() || !ipv6(hostname) {
        return Err(ValueError);
    }
    Ok(())
}

/// `IPv4Address._ip_int_from_string`.
fn ipv4(text: &str) -> Option<u32> {
    if text.is_empty() || text.contains('/') {
        return None;
    }
    let octets: Vec<&str> = text.split('.').collect();
    if octets.len() != 4 {
        return None;
    }
    let mut value = 0u32;
    for octet in octets {
        if octet.is_empty()
            || !octet.bytes().all(|b| b.is_ascii_digit())
            || octet.len() > 3
            || (octet != "0" && octet.starts_with('0'))
        {
            return None;
        }
        let number: u32 = octet.parse().ok()?;
        if number > 255 {
            return None;
        }
        value = value << 8 | number;
    }
    Some(value)
}

fn hextet(text: &str) -> bool {
    !text.is_empty() && text.len() <= 4 && text.bytes().all(|b| b.is_ascii_hexdigit())
}

/// `IPv6Address(text)`, including a scope id.
fn ipv6(text: &str) -> bool {
    if text.contains('/') {
        return false;
    }
    let address = match text.split_once('%') {
        Some((address, scope)) => {
            if scope.is_empty() || scope.contains('%') {
                return false;
            }
            address
        }
        None => text,
    };
    if address.is_empty() {
        return false;
    }
    let mut parts: Vec<String> = address.split(':').map(str::to_string).collect();
    if parts.len() < 3 {
        return false;
    }
    if parts.last().is_some_and(|last| last.contains('.')) {
        let Some(v4) = parts.pop().as_deref().and_then(ipv4) else {
            return false;
        };
        parts.push(format!("{:x}", v4 >> 16));
        parts.push(format!("{:x}", v4 & 0xffff));
    }
    if parts.len() > 9 {
        return false;
    }
    let mut skip = None;
    for (index, part) in parts.iter().enumerate().take(parts.len() - 1).skip(1) {
        if part.is_empty() {
            if skip.is_some() {
                return false;
            }
            skip = Some(index);
        }
    }
    let (hi, lo) = match skip {
        Some(index) => {
            let mut hi = index;
            let mut lo = parts.len() - index - 1;
            if parts[0].is_empty() {
                hi -= 1;
                if hi > 0 {
                    return false;
                }
            }
            if parts[parts.len() - 1].is_empty() {
                lo -= 1;
                if lo > 0 {
                    return false;
                }
            }
            if 8 < hi + lo + 1 {
                return false;
            }
            (hi, lo)
        }
        None => {
            if parts.len() != 8 || parts[0].is_empty() || parts[7].is_empty() {
                return false;
            }
            (8, 0)
        }
    };
    let first = if skip.is_some() && parts[0].is_empty() {
        1
    } else {
        0
    };
    parts[first..first + hi]
        .iter()
        .chain(parts[parts.len() - lo..].iter())
        .all(|part| hextet(part))
}

impl Split {
    fn userinfo(&self) -> (Option<&str>, Option<&str>) {
        match self.netloc.rsplit_once('@') {
            Some((info, _)) => match info.split_once(':') {
                Some((user, password)) => (Some(user), Some(password)),
                None => (Some(info), None),
            },
            None => (None, None),
        }
    }

    fn hostinfo(&self) -> (&str, Option<&str>) {
        let info = after_last_at(&self.netloc);
        let (hostname, port) = match info.split_once('[') {
            Some((_, bracketed)) => {
                let (hostname, after) = bracketed.split_once(']').unwrap_or((bracketed, ""));
                (hostname, after.split_once(':').map_or("", |(_, p)| p))
            }
            None => info.split_once(':').unwrap_or((info, "")),
        };
        (hostname, (!port.is_empty()).then_some(port))
    }

    /// `hostname is not None`.
    pub fn has_hostname(&self) -> bool {
        !self.hostinfo().0.is_empty()
    }

    pub fn username(&self) -> Option<&str> {
        self.userinfo().0
    }

    pub fn password(&self) -> Option<&str> {
        self.userinfo().1
    }

    /// `port`; `Err` is its `ValueError`.
    pub fn port(&self) -> Result<Option<u16>, ValueError> {
        match self.hostinfo().1 {
            None => Ok(None),
            Some(port) if port.bytes().all(|b| b.is_ascii_digit()) => {
                let digits = port.trim_start_matches('0');
                if digits.len() > 5 {
                    return Err(ValueError);
                }
                let value: u32 = if digits.is_empty() {
                    0
                } else {
                    digits.parse().map_err(|_| ValueError)?
                };
                u16::try_from(value).map(Some).map_err(|_| ValueError)
            }
            Some(_) => Err(ValueError),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn splits_like_python() {
        let split = urlsplit("\u{1}HTTPS://u:p@Example.test:8443/a/b?q#f").unwrap();
        assert_eq!(split.scheme, "https");
        assert_eq!(split.netloc, "u:p@Example.test:8443");
        assert_eq!(
            (
                split.path.as_str(),
                split.query.as_str(),
                split.fragment.as_str()
            ),
            ("/a/b", "q", "f")
        );
        assert_eq!((split.username(), split.password()), (Some("u"), Some("p")));
        assert_eq!(split.port(), Ok(Some(8443)));
        assert_eq!(urlsplit("https://x/i\t.svg").unwrap().path, "/i.svg");
        assert_eq!(urlsplit("http:x").unwrap().netloc, "");
        assert!(!urlsplit("https://").unwrap().has_hostname());
    }

    #[test]
    fn refuses_what_python_refuses() {
        for url in [
            "https://[::1",
            "https://::1]",
            "https://[1.2.3.4]",
            "https://[v.x]",
            "https://[fe80::1%]",
            "https://[1:2:3:4:5:6:7:8:9]",
            "https://[::ffff:1.2.3.04]",
            "https://[12345::]",
            "https://[::1]x",
            "https://x[::1]",
            "https://ex\u{2100}ample.test",
        ] {
            assert!(urlsplit(url).is_err(), "{url}");
        }
        for url in [
            "https://[::1]:8443",
            "https://[v1.x]",
            "https://[fe80::1%eth0]",
            "https://[1:2:3:4:5:6:7::]",
            "https://[::]",
            "https://[::ffff:1.2.3.4]",
            "https://\u{ff45}xample.test",
        ] {
            assert!(urlsplit(url).is_ok(), "{url}");
        }
        assert!(urlsplit("https://x:99999").unwrap().port().is_err());
        assert!(urlsplit("https://x:\u{663}").unwrap().port().is_err());
        assert_eq!(urlsplit("https://x:").unwrap().port(), Ok(None));
    }
}
