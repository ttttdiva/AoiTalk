//! AoiTalk unified Windows supervisor.
//!
//! One console owned by the scheduled task supervises Backend, Gemini,
//! Worker, SearXNG and Plugin. Every child is enrolled in its own
//! kill-on-close Job Object before it can execute; unrelated listeners are
//! never killed. See `engineering/windows_service_supervisor.md`.

pub mod cli;
pub mod config;
pub mod console;
pub mod file_lock;
pub mod http;
pub mod job;
pub mod launcher;
pub mod log;
pub mod platform;
pub mod process;
pub mod status;
pub mod supervisor;
pub mod tcp_owner;

#[cfg(test)]
mod tests;
