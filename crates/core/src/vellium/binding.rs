//! Preflight for the existing AoiTalk model route. Authorization and profile
//! lookup belong to the server. No provider, retries or scheduling live here.
use crate::character::Scope;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Binding {
    pub owner_id: String,
    pub character_id: String,
    pub profile_id: String,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ModelPurpose {
    Generation,
    Analysis,
}

/// IDs supplied by the engine for a single call.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ModelTarget<'a> {
    pub scope: &'a Scope,
    pub character_id: &'a str,
    pub profile_id: &'a str,
}

#[derive(Debug, PartialEq, Eq)]
pub enum CallError<E> {
    ScopeMismatch,
    Stopped,
    Failed(E),
}

impl Binding {
    /// Use a server-loaded binding and the independently authorized speaker
    /// and branch. Pass only trusted IDs to the route. Its closure carries the
    /// native model request, including the original settings and stop signal.
    pub fn dispatch<T, E>(
        &self,
        authorized_scope: &Scope,
        authorized_character_id: &str,
        target: ModelTarget<'_>,
        purpose: ModelPurpose,
        stopped: impl Fn() -> bool,
        route: impl FnOnce(ModelPurpose, ModelTarget<'_>) -> Result<T, CallError<E>>,
    ) -> Result<T, CallError<E>> {
        let trusted = ModelTarget {
            scope: authorized_scope,
            character_id: authorized_character_id,
            profile_id: &self.profile_id,
        };
        let ids = [
            self.owner_id.as_str(),
            authorized_scope.conversation_id.as_str(),
            authorized_scope.branch_id.as_str(),
            authorized_character_id,
            self.profile_id.as_str(),
        ];
        if self.owner_id != authorized_scope.owner_id
            || self.character_id != authorized_character_id
            || target != trusted
            || ids.iter().any(|id| {
                id.is_empty() || id.len() > 256 || id.trim() != *id || id.contains(char::is_control)
            })
        {
            return Err(CallError::ScopeMismatch);
        }
        if stopped() {
            return Err(CallError::Stopped);
        }
        let result = route(purpose, trusted)?;
        if stopped() {
            return Err(CallError::Stopped);
        }
        Ok(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;

    const PURPOSES: [ModelPurpose; 2] = [ModelPurpose::Generation, ModelPurpose::Analysis];

    fn fixture() -> (Binding, Scope) {
        (
            Binding {
                owner_id: "owner".into(),
                character_id: "speaker".into(),
                profile_id: "profile".into(),
            },
            Scope {
                owner_id: "owner".into(),
                conversation_id: "conversation".into(),
                branch_id: "branch".into(),
            },
        )
    }

    #[test]
    fn mismatches_never_reach_the_route() {
        let (binding, scope) = fixture();
        let other_owner = Scope {
            owner_id: "other".into(),
            ..scope.clone()
        };
        let other_chat = Scope {
            conversation_id: "other".into(),
            ..scope.clone()
        };
        let other_branch = Scope {
            branch_id: "other".into(),
            ..scope.clone()
        };
        let target = ModelTarget {
            scope: &scope,
            character_id: "speaker",
            profile_id: "profile",
        };
        for purpose in PURPOSES {
            let deny = |stored: &Binding, speaker: &str, requested: ModelTarget<'_>| {
                let result: Result<(), CallError<()>> = stored.dispatch(
                    &scope,
                    speaker,
                    requested,
                    purpose,
                    || false,
                    |_, _| panic!("unexpected model call"),
                );
                assert_eq!(result, Err(CallError::ScopeMismatch));
            };
            for wrong in [&other_owner, &other_chat, &other_branch] {
                deny(
                    &binding,
                    "speaker",
                    ModelTarget {
                        scope: wrong,
                        ..target
                    },
                );
            }
            deny(
                &binding,
                "speaker",
                ModelTarget {
                    character_id: "other",
                    ..target
                },
            );
            deny(
                &binding,
                "speaker",
                ModelTarget {
                    profile_id: "other",
                    ..target
                },
            );
            deny(
                &Binding {
                    owner_id: "other".into(),
                    ..binding.clone()
                },
                "speaker",
                target,
            );
            deny(
                &binding,
                "other",
                ModelTarget {
                    character_id: "other",
                    ..target
                },
            );
            deny(
                &Binding {
                    profile_id: String::new(),
                    ..binding.clone()
                },
                "speaker",
                ModelTarget {
                    profile_id: "",
                    ..target
                },
            );
        }
    }

    #[test]
    fn both_purposes_forward_once_and_preserve_stop_and_failure() {
        let (binding, scope) = fixture();
        let target = ModelTarget {
            scope: &scope,
            character_id: "speaker",
            profile_id: "profile",
        };
        for purpose in PURPOSES {
            let calls = Cell::new(0);
            let stopped = Cell::new(false);
            let run = |outcome: Result<u32, CallError<&'static str>>, stop_during_call: bool| {
                binding.dispatch(
                    &scope,
                    "speaker",
                    target,
                    purpose,
                    || stopped.get(),
                    |kind, actual| {
                        assert_eq!((kind, actual), (purpose, target));
                        calls.set(calls.get() + 1);
                        stopped.set(stop_during_call);
                        outcome
                    },
                )
            };
            assert_eq!(run(Ok(42), false), Ok(42));
            assert_eq!(
                run(Err(CallError::Failed("quota")), false),
                Err(CallError::Failed("quota"))
            );
            assert_eq!(run(Err(CallError::Stopped), false), Err(CallError::Stopped));
            assert_eq!(run(Ok(42), true), Err(CallError::Stopped));
            assert_eq!(calls.get(), 4);
            assert_eq!(run(Ok(42), false), Err(CallError::Stopped));
            assert_eq!(calls.get(), 4);
        }
    }
}
