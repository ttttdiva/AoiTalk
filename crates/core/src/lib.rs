#![forbid(unsafe_code)]

// edition:personal begin character
#[cfg(feature = "characters")]
pub mod character;
// edition:personal end character
pub mod memory;
// edition:personal begin character
#[cfg(feature = "characters")]
pub mod vellium;
// edition:personal end character
