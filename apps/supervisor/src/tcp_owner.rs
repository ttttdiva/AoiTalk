//! TCP listener ownership via `GetExtendedTcpTable`.
//!
//! Readiness and shutdown probe `127.0.0.1`, so a listener counts toward the
//! owner of a port only if it may serve loopback: IPv4 loopback, the IPv4
//! wildcard, and every IPv6 or unknown address. A separate LAN listener on
//! the same port (for example a proxy on 192.168.x.y) is ignored.

use std::collections::BTreeSet;
use std::io;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr, TcpStream};
use std::time::Duration;

use windows_sys::Win32::Foundation::{ERROR_INSUFFICIENT_BUFFER, NO_ERROR};
use windows_sys::Win32::NetworkManagement::IpHelper::{
    GetExtendedTcpTable, MIB_TCP6ROW_OWNER_PID, MIB_TCPROW_OWNER_PID, TCP_TABLE_OWNER_PID_LISTENER,
};

const AF_INET: u32 = 2;
const AF_INET6: u32 = 23;

/// A listening TCP socket and its owning process.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Listener {
    /// `None` when the address could not be determined.
    pub addr: Option<IpAddr>,
    pub port: u16,
    pub pid: u32,
}

fn table(family: u32) -> io::Result<Vec<u32>> {
    let mut size: u32 = 0;
    let mut buffer: Vec<u32> = Vec::new();
    for _ in 0..8 {
        // SAFETY: `buffer` provides at least `size` bytes (or is null with size 0).
        let result = unsafe {
            GetExtendedTcpTable(
                if buffer.is_empty() {
                    std::ptr::null_mut()
                } else {
                    buffer.as_mut_ptr().cast()
                },
                &mut size,
                0,
                family,
                TCP_TABLE_OWNER_PID_LISTENER,
                0,
            )
        };
        match result {
            NO_ERROR if !buffer.is_empty() => return Ok(buffer),
            NO_ERROR => return Ok(vec![0]),
            ERROR_INSUFFICIENT_BUFFER => buffer = vec![0u32; (size as usize).div_ceil(4) + 16],
            other => return Err(io::Error::from_raw_os_error(other as i32)),
        }
    }
    Err(io::Error::other("TCP table kept growing"))
}

fn rows<T: Copy>(buffer: &[u32]) -> Vec<T> {
    let count = buffer.first().copied().unwrap_or(0) as usize;
    let bytes = std::mem::size_of_val(buffer);
    // Rows follow the leading DWORD count; MIB rows are DWORD aligned.
    let available = bytes.saturating_sub(4) / std::mem::size_of::<T>();
    let base = buffer.as_ptr().wrapping_add(1).cast::<T>();
    (0..count.min(available))
        // SAFETY: index is bounded by the allocated buffer; rows are POD.
        .map(|index| unsafe { base.add(index).read_unaligned() })
        .collect()
}

fn port(raw: u32) -> u16 {
    u16::from_be((raw & 0xffff) as u16)
}

/// All listening TCP sockets (IPv4 and IPv6) with owner PIDs.
pub fn listeners() -> io::Result<Vec<Listener>> {
    let mut result: Vec<Listener> = rows::<MIB_TCPROW_OWNER_PID>(&table(AF_INET)?)
        .into_iter()
        .map(|row| Listener {
            addr: Some(IpAddr::V4(Ipv4Addr::from(u32::from_be(row.dwLocalAddr)))),
            port: port(row.dwLocalPort),
            pid: row.dwOwningPid,
        })
        .collect();
    result.extend(
        rows::<MIB_TCP6ROW_OWNER_PID>(&table(AF_INET6)?)
            .into_iter()
            .map(|row| Listener {
                addr: Some(IpAddr::V6(Ipv6Addr::from(row.ucLocalAddr))),
                port: port(row.dwLocalPort),
                pid: row.dwOwningPid,
            }),
    );
    Ok(result)
}

/// Whether a listener on `addr` may answer a probe to `127.0.0.1`.
pub fn may_serve_loopback(addr: Option<IpAddr>) -> bool {
    match addr {
        Some(IpAddr::V4(ip)) => ip.is_loopback() || ip.is_unspecified(),
        // IPv6 (including `::`) and unknown owners stay in scope.
        Some(IpAddr::V6(_)) | None => true,
    }
}

/// The single process that owns `port` for loopback probes, decided from a
/// listener snapshot. Two or more candidate owners mean "not owned".
pub fn sole_loopback_owner(listeners: &[Listener], port: u16) -> Option<u32> {
    let owners: BTreeSet<u32> = listeners
        .iter()
        .filter(|l| l.port == port && may_serve_loopback(l.addr))
        .map(|l| l.pid)
        .collect();
    match owners.len() {
        1 => owners.into_iter().next(),
        _ => None,
    }
}

/// `listener_owned`: exactly one loopback-capable owner, and `owns` accepts it.
pub fn listener_owned_in(listeners: &[Listener], port: u16, owns: impl Fn(u32) -> bool) -> bool {
    sole_loopback_owner(listeners, port).is_some_and(owns)
}

/// Live variant of [`listener_owned_in`]; errors count as "not owned".
pub fn listener_owned(port: u16, owns: impl Fn(u32) -> bool) -> bool {
    listeners().is_ok_and(|all| listener_owned_in(&all, port, owns))
}

/// Whether something accepts TCP connections on `127.0.0.1:port`.
pub fn tcp_open(port: u16) -> bool {
    let addr = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    TcpStream::connect_timeout(&addr, Duration::from_millis(500)).is_ok()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    fn listener(ip: Option<&str>, pid: u32) -> Listener {
        Listener {
            addr: ip.map(|ip| ip.parse().unwrap()),
            port: 3000,
            pid,
        }
    }

    /// Port of `test_listener_owner_matches_local_probe_with_separate_lan_proxy`.
    #[test]
    fn listener_owner_matches_local_probe_with_separate_lan_proxy() {
        let owns = |pid: u32| pid == 42;
        let mut sockets = vec![listener(Some("192.168.0.1"), 73)];
        assert!(!listener_owned_in(&sockets, 3000, owns));
        sockets.push(listener(Some("127.0.0.1"), 42));
        assert!(listener_owned_in(&sockets, 3000, owns));
        for address in [Some("0.0.0.0"), Some("::"), None, Some("127.0.0.1")] {
            sockets.push(listener(address, 73));
            assert!(!listener_owned_in(&sockets, 3000, owns), "{address:?}");
            sockets.pop();
        }
        // Another port never counts, and a foreign sole owner is rejected.
        assert!(!listener_owned_in(&sockets, 3002, owns));
        assert!(!listener_owned_in(&[listener(Some("::1"), 73)], 3000, owns));
    }

    #[test]
    fn live_table_reports_own_listeners() {
        let v4 = TcpListener::bind("127.0.0.1:0").unwrap();
        let v4_port = v4.local_addr().unwrap().port();
        let all = listeners().unwrap();
        let me = std::process::id();
        assert!(all.iter().any(|l| l.port == v4_port
            && l.pid == me
            && l.addr == Some(IpAddr::V4(Ipv4Addr::LOCALHOST))));
        assert!(listener_owned(v4_port, |pid| pid == me));
        assert!(!listener_owned(v4_port, |_| false));
        if let Ok(v6) = TcpListener::bind("[::1]:0") {
            let v6_port = v6.local_addr().unwrap().port();
            let all = listeners().unwrap();
            assert!(all.iter().any(|l| l.port == v6_port
                && l.pid == me
                && l.addr == Some(IpAddr::V6(Ipv6Addr::LOCALHOST))));
        }
        assert!(tcp_open(v4_port));
        drop(v4);
        assert!(!tcp_open(v4_port));
    }
}
