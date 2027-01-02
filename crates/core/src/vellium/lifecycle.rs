//! Vellium 49be0c0 characterEngine/lifecycle.ts, without an executor.
//! Callers serialize transitions through one process-local Lifecycle and recheck
//! pending requests after cancellation, work completion, or lane release.
use std::collections::VecDeque;
use std::sync::{Arc, Mutex};
use std::task::Poll;

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct WorkScope {
    pub chat_id: String,
    pub branch_id: Option<String>,
    pub character_id: Option<String>,
}
impl WorkScope {
    fn matches(&self, entry: &Self) -> bool {
        let chat = self.chat_id.is_empty() || self.chat_id == entry.chat_id;
        let branch = self
            .branch_id
            .as_deref()
            .is_none_or(|b| b.is_empty() || Some(b) == entry.branch_id.as_deref());
        // A batch without a specific character covers all participants.
        let character = self.character_id.as_deref().is_none_or(|c| {
            c.is_empty()
                || entry
                    .character_id
                    .as_deref()
                    .is_none_or(|id| id.is_empty() || c == id)
        });
        chat && branch && character
    }
}
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum WorkKind {
    #[default]
    Background,
    Context,
}

#[derive(Debug, PartialEq, Eq, thiserror::Error)]
#[error("Character Engine work was superseded")]
pub struct AbortError;

#[derive(Debug, Default)]
struct SignalState {
    aborted: bool,
    parent: Option<AbortSignal>,
}

#[derive(Clone, Debug, Default)]
pub struct AbortSignal(Arc<Mutex<SignalState>>);
impl AbortSignal {
    fn state(&self) -> std::sync::MutexGuard<'_, SignalState> {
        self.0
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
    }
    pub fn abort(&self) {
        self.state().aborted = true;
    }
    pub fn aborted(&self) -> bool {
        let state = self.state();
        state.aborted || state.parent.as_ref().is_some_and(Self::aborted)
    }
    fn detach(&self) {
        let mut state = self.state();
        if let Some(parent) = state.parent.take() {
            state.aborted |= parent.aborted();
        }
    }
}

#[derive(Clone, Debug)]
pub struct Work {
    signal: AbortSignal,
}
impl Work {
    pub fn signal(&self) -> &AbortSignal {
        &self.signal
    }
    pub fn is_current(&self) -> bool {
        !self.signal.aborted()
    }
    fn same(&self, other: &Self) -> bool {
        Arc::ptr_eq(&self.signal.0, &other.signal.0)
    }
}
struct Entry {
    scope: WorkScope,
    kind: WorkKind,
    work: Work,
}

#[derive(Debug)]
pub struct Foreground {
    pending: Vec<Work>,
}
#[derive(Debug)]
pub struct Helper {
    signal: AbortSignal,
}

#[derive(Default)]
pub struct Lifecycle {
    work: Vec<Entry>,
    foreground: Vec<Arc<Foreground>>,
    waiting: VecDeque<Arc<Helper>>,
    active: Option<Arc<Helper>>,
}

impl Lifecycle {
    pub fn register(
        &mut self,
        scope: WorkScope,
        kind: WorkKind,
        parent: Option<&AbortSignal>,
    ) -> Work {
        let signal = AbortSignal::default();
        signal.state().parent = parent.cloned();
        let work = Work { signal };
        self.work.push(Entry {
            scope,
            kind,
            work: work.clone(),
        });
        work
    }
    pub fn invalidate(&self, scope: &WorkScope) {
        for entry in &self.work {
            if scope.matches(&entry.scope) {
                entry.work.signal.abort();
            }
        }
    }
    pub fn finish(&mut self, work: &Work) {
        if let Some(i) = self.work.iter().position(|entry| entry.work.same(work)) {
            self.work.swap_remove(i).work.signal.detach();
        }
    }

    /// Snapshot only work present at the beginning of this generation.
    pub fn begin_foreground_generation(&mut self) -> Arc<Foreground> {
        let pending = self
            .work
            .iter()
            .filter(|entry| entry.kind == WorkKind::Background)
            .map(|entry| {
                entry.work.signal.abort();
                entry.work.clone()
            })
            .collect();
        let ticket = Arc::new(Foreground { pending });
        self.foreground.push(ticket.clone());
        ticket
    }
    pub fn foreground_ready(&self, ticket: &Arc<Foreground>) -> bool {
        self.foreground.iter().any(|t| Arc::ptr_eq(t, ticket))
            && !ticket
                .pending
                .iter()
                .any(|w| self.work.iter().any(|e| e.work.same(w)))
    }
    pub fn finish_foreground(&mut self, ticket: &Arc<Foreground>) {
        if self.foreground_ready(ticket) {
            self.foreground.retain(|t| !Arc::ptr_eq(t, ticket));
        }
    }
    pub fn wait_for_foreground(&self, signal: &AbortSignal) -> Poll<Result<(), AbortError>> {
        if signal.aborted() {
            Poll::Ready(Err(AbortError))
        } else if self.foreground.is_empty() {
            Poll::Ready(Ok(()))
        } else {
            Poll::Pending
        }
    }
    pub fn acquire_helper_slot(&mut self, signal: &AbortSignal) -> Result<Arc<Helper>, AbortError> {
        if signal.aborted() {
            return Err(AbortError);
        }
        let ticket = Arc::new(Helper {
            signal: signal.clone(),
        });
        self.waiting.push_back(ticket.clone());
        Ok(ticket)
    }
    /// Cancellation removes waiters, but a running helper owns its lane until
    /// explicit release even if its model request is being cancelled.
    pub fn poll_helper(&mut self, ticket: &Arc<Helper>) -> Poll<Result<(), AbortError>> {
        if self.active.as_ref().is_some_and(|t| Arc::ptr_eq(t, ticket)) {
            return Poll::Ready(Ok(()));
        }
        self.waiting.retain(|t| !t.signal.aborted());
        match self.waiting.iter().position(|t| Arc::ptr_eq(t, ticket)) {
            None => Poll::Ready(Err(AbortError)),
            Some(0) if self.active.is_none() => {
                self.active = self.waiting.pop_front();
                Poll::Ready(Ok(()))
            }
            _ => Poll::Pending,
        }
    }
    pub fn release_helper(&mut self, ticket: &Arc<Helper>) {
        if self.active.as_ref().is_some_and(|t| Arc::ptr_eq(t, ticket)) {
            self.active = None;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn branch(id: &str) -> WorkScope {
        WorkScope {
            chat_id: "chat".into(),
            branch_id: Some(id.into()),
            character_id: None,
        }
    }
    #[test]
    fn invalidation_is_permanent_and_scoped() {
        let mut engine = Lifecycle::default();
        let old = engine.register(branch("old"), WorkKind::Background, None);
        let other = engine.register(branch("other"), WorkKind::Background, None);
        engine.invalidate(&branch("old"));
        let replacement = engine.register(branch("old"), WorkKind::Background, None);
        assert!(!old.is_current());
        assert!(other.is_current() && replacement.is_current());
        engine.invalidate(&WorkScope::default());
        assert!(!replacement.is_current() && !old.is_current() && !other.is_current());
    }
    #[test]
    fn profile_changes_include_branch_wide_batches() {
        let mut engine = Lifecycle::default();
        let batch = engine.register(branch("branch"), WorkKind::Background, None);
        let other = engine.register(
            WorkScope {
                character_id: Some("other".into()),
                ..branch("branch")
            },
            WorkKind::Context,
            None,
        );
        engine.invalidate(&WorkScope {
            character_id: Some("participant".into()),
            ..WorkScope::default()
        });
        assert!(!batch.is_current());
        assert!(other.is_current());
    }
    #[test]
    fn cancelled_waiter_cannot_release_its_predecessor() -> Result<(), AbortError> {
        let mut engine = Lifecycle::default();
        let running = AbortSignal::default();
        let first = engine.acquire_helper_slot(&running)?;
        assert_eq!(engine.poll_helper(&first), Poll::Ready(Ok(())));
        let cancelled = AbortSignal::default();
        let second = engine.acquire_helper_slot(&cancelled)?;
        let third = engine.acquire_helper_slot(&AbortSignal::default())?;
        cancelled.abort();
        assert_eq!(engine.poll_helper(&second), Poll::Ready(Err(AbortError)));
        running.abort();
        assert!(engine.poll_helper(&third).is_pending());
        engine.release_helper(&first);
        assert_eq!(engine.poll_helper(&third), Poll::Ready(Ok(())));
        engine.release_helper(&third);
        Ok(())
    }
    #[test]
    fn foreground_waits_for_background_completion_only() {
        let mut engine = Lifecycle::default();
        let background = engine.register(branch("branch"), WorkKind::Background, None);
        let context = engine.register(branch("branch"), WorkKind::Context, None);
        let primary = engine.begin_foreground_generation();
        assert!(!background.is_current() && context.is_current());
        assert!(!engine.foreground_ready(&primary));
        let second = engine.begin_foreground_generation();
        let later = engine.register(branch("branch"), WorkKind::Background, None);
        engine.finish(&background);
        assert!(engine.foreground_ready(&primary));
        assert!(engine.wait_for_foreground(later.signal()).is_pending());
        engine.finish_foreground(&primary);
        engine.finish_foreground(&primary);
        assert!(engine.wait_for_foreground(later.signal()).is_pending());
        engine.finish_foreground(&second);
        assert_eq!(
            engine.wait_for_foreground(later.signal()),
            Poll::Ready(Ok(()))
        );
    }
    #[test]
    fn cancellation_while_waiting_is_immediate() {
        let mut engine = Lifecycle::default();
        let primary = engine.begin_foreground_generation();
        let parent = AbortSignal::default();
        let work = engine.register(branch("branch"), WorkKind::Background, Some(&parent));
        assert!(engine.wait_for_foreground(work.signal()).is_pending());
        parent.abort();
        assert_eq!(
            engine.wait_for_foreground(work.signal()),
            Poll::Ready(Err(AbortError))
        );
        engine.finish(&work);
        engine.finish_foreground(&primary);
        assert!(!work.is_current());
    }
    #[test]
    fn already_aborted_signal_and_detached_parent() {
        let mut engine = Lifecycle::default();
        let parent = AbortSignal::default();
        let done = engine.register(branch("branch"), WorkKind::Background, Some(&parent));
        engine.finish(&done);
        parent.abort();
        assert!(done.is_current());
        let work = engine.register(branch("branch"), WorkKind::Background, Some(&parent));
        assert!(!work.is_current());
        assert!(engine.acquire_helper_slot(&parent).is_err());
        assert_eq!(
            engine.wait_for_foreground(&parent),
            Poll::Ready(Err(AbortError))
        );
    }
}
