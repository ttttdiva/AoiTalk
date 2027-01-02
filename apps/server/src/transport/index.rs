use super::{Registration, Scope};
use std::collections::HashMap;

/// The application validates the supplied index again before invoking a handler.
/// Unknown converters and optional mounts use its own ordered resolution.
#[derive(Default)]
pub struct Index {
    methods: HashMap<String, matchit::Router<usize>>,
}

impl Index {
    pub fn new(table: Vec<Registration>) -> Self {
        let mut this = Self::default();
        for (slot, method, path) in table {
            if method == "MOUNT" {
                continue;
            }
            let mut translated = String::new();
            let mut ok = true;
            for part in path.split('/').skip(1) {
                translated.push('/');
                if part.starts_with('{') && part.ends_with(":path}") {
                    translated.push_str("{*");
                    translated.push_str(&part[1..part.len() - 6]);
                    translated.push('}');
                } else if part.contains(':') {
                    ok = false;
                    break;
                } else {
                    translated.push_str(part)
                }
            }
            if !ok {
                continue;
            }
            // The first registration wins for duplicate method/pattern pairs.
            let _ = this
                .methods
                .entry(method)
                .or_default()
                .insert(translated, slot);
        }
        this
    }

    pub fn lookup(&self, scope: &Scope) -> Option<usize> {
        let method = if scope.websocket {
            "WEBSOCKET"
        } else {
            scope.method.as_str()
        };
        self.methods
            .get(method)?
            .at(&scope.path)
            .ok()
            .map(|m| *m.value)
    }
}
