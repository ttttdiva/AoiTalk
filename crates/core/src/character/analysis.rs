//! Scope an asynchronous state helper independently of the conversation generator.
//! The adapter keeps the ticket locally. Only accepted source text at the listed
//! revisions, not the ticket or the unfiltered timeline, goes to the helper.

use super::{
    Analysis, Change, CharacterError, Profile, Projection, ProjectionRequest, Scope, Source,
    project, visit_visible,
};
use std::collections::VecDeque;

/// Never deserialize this from a model or client. The storage generation must
/// advance even for an off→on cycle with otherwise identical effective settings.
#[derive(Debug, PartialEq, Eq)]
pub struct PreparedAnalysis {
    generation: u64,
    scope: Scope,
    profile: Profile,
    prior: Vec<Source>,
    source: Source,
}

impl PreparedAnalysis {
    pub fn sources(&self) -> impl Iterator<Item = &Source> {
        self.prior.iter().chain(std::iter::once(&self.source))
    }
}

impl ProjectionRequest {
    /// Offer the helper a bounded window of visible original messages. By recording
    /// the window we can later invalidate analyses that used a corrected source.
    pub fn prepare_analysis(
        &self,
        generation: u64,
        prior_limit: usize,
    ) -> Result<PreparedAnalysis, CharacterError> {
        let last = self.turns.last().ok_or(CharacterError::Ineligible)?;
        if !self.enabled {
            return Err(CharacterError::Ineligible);
        }
        let limit = prior_limit.min(64);
        let mut prior = VecDeque::with_capacity(limit);
        let mut source = None;
        visit_visible(self, |turn, analysis| {
            if turn.message_id == last.message_id {
                if analysis.is_some() {
                    return Err(CharacterError::Conflict);
                }
                source = Some(turn.source());
            } else if limit != 0 {
                if prior.len() == limit {
                    prior.pop_front();
                }
                prior.push_back(turn.source());
            }
            Ok(())
        })?;
        Ok(PreparedAnalysis {
            generation,
            scope: self.scope.clone(),
            profile: self.profile.clone(),
            prior: prior.into(),
            source: source.ok_or(CharacterError::Ineligible)?,
        })
    }

    /// Recheck in the write transaction. Persist the new analysis only if the
    /// same generation still owns the branch. CAS and durability belong to I/O.
    pub fn accept_analysis(
        &mut self,
        generation: u64,
        ticket: PreparedAnalysis,
        changes: Vec<Change>,
    ) -> Result<Projection, CharacterError> {
        if generation != ticket.generation
            || self.scope != ticket.scope
            || self.profile != ticket.profile
            || self.prepare_analysis(generation, ticket.prior.len())? != ticket
        {
            return Err(CharacterError::Stale);
        }
        let last = self.turns.last_mut().ok_or(CharacterError::Ineligible)?;
        last.analyses.push(Analysis {
            source_revision: ticket.source.revision,
            character_id: ticket.profile.character_id,
            depends_on: ticket.prior,
            pinned: false,
            forgotten: false,
            changes,
        });
        let result = project(self);
        if result.is_err()
            && let Some(last) = self.turns.last_mut()
        {
            last.analyses.pop();
        }
        result
    }
}
