use std::fs;
use std::net::{IpAddr, Ipv4Addr, UdpSocket};
use std::path::PathBuf;

use rcgen::{CertificateParams, DistinguishedName, DnType, KeyPair, SanType};

use crate::paths::{cert_ip_path, cert_path, key_path};

/// Detect the primary LAN IPv4 address of this machine.
pub fn get_lan_ip() -> String {
    if let Ok(sock) = UdpSocket::bind("0.0.0.0:0") {
        if sock.connect("8.8.8.8:80").is_ok() {
            if let Ok(addr) = sock.local_addr() {
                if let IpAddr::V4(v4) = addr.ip() {
                    if !v4.is_loopback() {
                        return v4.to_string();
                    }
                }
            }
        }
    }
    "127.0.0.1".to_string()
}

/// Ensure a valid self-signed certificate exists for the current LAN IPv4
/// stored in `%APPDATA%\GyroWheel`. Regenerates if missing or IP changed.
pub fn ensure_cert(lan_ip: Option<&str>) -> Result<(PathBuf, PathBuf, String), String> {
    let ip_str = lan_ip
        .map(|s| s.to_string())
        .unwrap_or_else(get_lan_ip);

    let c_path = cert_path();
    let k_path = key_path();
    let ip_marker = cert_ip_path();

    if c_path.exists() && k_path.exists() {
        if let Ok(saved_ip) = fs::read_to_string(&ip_marker) {
            if saved_ip.trim() == ip_str {
                return Ok((c_path, k_path, ip_str));
            }
        }
    }

    let mut params = CertificateParams::default();
    let mut dn = DistinguishedName::new();
    dn.push(DnType::CommonName, ip_str.clone());
    dn.push(DnType::OrganizationName, "GyroWheel");
    params.distinguished_name = dn;

    let mut sans = vec![
        SanType::IpAddress(IpAddr::V4(Ipv4Addr::LOCALHOST)),
        SanType::DnsName("localhost".try_into().map_err(|e| format!("{e}"))?),
    ];
    if let Ok(v4) = ip_str.parse::<Ipv4Addr>() {
        if v4 != Ipv4Addr::LOCALHOST {
            sans.push(SanType::IpAddress(IpAddr::V4(v4)));
        }
    }
    params.subject_alt_names = sans;

    let key_pair = KeyPair::generate().map_err(|e| format!("Key generation failed: {e}"))?;
    let cert = params
        .self_signed(&key_pair)
        .map_err(|e| format!("Cert generation failed: {e}"))?;

    if let Some(parent) = c_path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    fs::write(&c_path, cert.pem()).map_err(|e| format!("Write cert.pem failed: {e}"))?;
    fs::write(&k_path, key_pair.serialize_pem())
        .map_err(|e| format!("Write key.pem failed: {e}"))?;
    let _ = fs::write(&ip_marker, &ip_str);

    Ok((c_path, k_path, ip_str))
}
