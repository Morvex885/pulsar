//! Minimal HTTPS GET on rustls (ring provider). Certificates are verified against a PEM CA bundle
//! (the firmware's, `CA_BUNDLE`), host names by rustls. The HTTP layer, its limits and its error
//! texts are those of the C++ client this replaces (OpenSSL through dlopen).

use std::borrow::Cow;
use std::cell::Cell;
use std::fmt::{self, Display};
use std::io;
use std::path::{Path, PathBuf};
use std::pin::Pin;
use std::sync::Arc;
use std::task::{Context, Poll};
use std::time::Duration;

use pulsar_core::i18n::Language;
use rustls::{CertificateError, ClientConfig, RootCertStore};
use rustls_pki_types::pem::PemObject;
use rustls_pki_types::{CertificateDer, ServerName};
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, ReadBuf};
use tokio::net::TcpStream;
use tokio::sync::Notify;
use tokio::time::{Instant, Sleep};
use tokio_rustls::TlsConnector;

use crate::messages as msg;

/// The firmware's CA bundle (both models).
pub const CA_BUNDLE: &str = "/etc/ssl/certs/ca-certificates.crt";
/// Per address of the host.
const CONNECT_TIMEOUT: Duration = Duration::from_secs(10);
/// Per read or write once connected (the C++ client's SO_RCVTIMEO / SO_SNDTIMEO).
const IO_TIMEOUT: Duration = Duration::from_secs(20);
/// The response header must end within this many buffered bytes.
const MAX_HEAD: usize = 65536;
// Предел строки размера чанка, включая CRLF.
const MAX_CHUNK_LINE: usize = 65536;
const READ_CHUNK: usize = 16384;

#[derive(Debug)]
pub enum HttpsError {
    CaLoad(PathBuf),
    TlsSetup(rustls::Error),
    Cancelled,
    BadUrl(String),
    ResolveService(String),
    Resolve(String, io::Error),
    ConnectNoAddress(String),
    ConnectTimeout(String),
    Connect(String, io::Error),
    InvalidServerName(String, rustls_pki_types::InvalidDnsNameError),
    Tls(String, io::Error),
    RequestWrite(io::Error),
    ResponseRead(io::Error),
    BadStatus,
    ClosedInHeader,
    ClosedInBody,
    TooLarge,
}

impl HttpsError {
    pub fn render(&self, lang: Language) -> impl Display + '_ {
        fmt::from_fn(move |f| match self {
            Self::CaLoad(path) => msg::ca_load(lang, path.display()).fmt(f),
            Self::TlsSetup(err) => msg::tls_setup(lang, err).fmt(f),
            Self::Cancelled => f.write_str(msg::cancelled(lang)),
            Self::BadUrl(url) => msg::bad_url(lang, url).fmt(f),
            Self::ResolveService(host) => msg::resolve_service(lang, host).fmt(f),
            Self::Resolve(host, err) => {
                // std prepends this to getaddrinfo's message.
                let text = err.to_string();
                let gai = text
                    .strip_prefix("failed to lookup address information: ")
                    .unwrap_or(&text);
                msg::resolve(lang, host, gai).fmt(f)
            }
            Self::ConnectNoAddress(host) => msg::connect_no_address(lang, host).fmt(f),
            Self::ConnectTimeout(host) => msg::connect_timeout(lang, host).fmt(f),
            Self::Connect(host, err) => msg::connect(lang, host, os_text(err)).fmt(f),
            Self::InvalidServerName(host, err) => write!(f, "TLS {host}: {err}"),
            Self::Tls(host, err) => {
                match err
                    .get_ref()
                    .and_then(|e| e.downcast_ref::<rustls::Error>())
                {
                    Some(rustls::Error::InvalidCertificate(cert)) => {
                        msg::tls_certificate(lang, host, certificate_text(lang, cert)).fmt(f)
                    }
                    Some(tls_err) => write!(f, "TLS {host}: {tls_err}"),
                    None => write!(f, "TLS {host}: {}", io_text(lang, err)),
                }
            }
            Self::RequestWrite(err) => msg::request_write(lang, io_text(lang, err)).fmt(f),
            Self::ResponseRead(err) => msg::response_read(lang, io_text(lang, err)).fmt(f),
            Self::BadStatus => f.write_str(msg::bad_status(lang)),
            Self::ClosedInHeader => f.write_str(msg::closed_in_header(lang)),
            Self::ClosedInBody => f.write_str(msg::closed_in_body(lang)),
            Self::TooLarge => f.write_str(msg::too_large(lang)),
        })
    }
}

#[derive(Debug, Default)]
pub struct HttpsResponse {
    /// HTTP status of the final response; 0 = transport/TLS error.
    pub status: i32,
    pub body: Vec<u8>,
    /// Location of a redirect that was not followed.
    pub location: String,
    /// Set when status == 0 (including a body over max_bytes).
    pub error: Option<HttpsError>,
}

/// TLS client settings: trust anchors of a PEM bundle; TLS 1.2 and 1.3 (rustls has nothing
/// older); SNI and host name verification.
#[derive(Clone)]
pub struct Tls {
    connector: TlsConnector,
}

impl Tls {
    /// Reads and parses the bundle (blocking: call it off the runtime thread in the daemon).
    pub fn load(ca_bundle: &Path) -> Result<Tls, HttpsError> {
        let fail = || HttpsError::CaLoad(ca_bundle.to_path_buf());
        let pem = std::fs::read(ca_bundle).map_err(|_| fail())?;
        let mut roots = RootCertStore::empty();
        // Best effort, like OpenSSL's loader: bundles carry certificates webpki cannot parse.
        let (added, _) = roots
            .add_parsable_certificates(CertificateDer::pem_slice_iter(&pem).filter_map(Result::ok));
        if added == 0 {
            return Err(fail());
        }
        let provider = Arc::new(rustls::crypto::ring::default_provider());
        let config = ClientConfig::builder_with_provider(provider)
            .with_safe_default_protocol_versions()
            .map_err(HttpsError::TlsSetup)?
            .with_root_certificates(roots)
            .with_no_client_auth();
        Ok(Tls {
            connector: TlsConnector::from(Arc::new(config)),
        })
    }
}

/// Stops a running `https_get` at its next await point; it then reports cancellation.
#[derive(Default)]
pub struct Cancel {
    set: Cell<bool>,
    notify: Notify,
}

impl Cancel {
    pub fn cancel(&self) {
        self.set.set(true);
        self.notify.notify_waiters();
    }

    pub fn is_set(&self) -> bool {
        self.set.get()
    }

    pub(crate) async fn cancelled(&self) {
        // Created before the check: notify_waiters reaches it even before its first poll.
        let notified = self.notify.notified();
        if !self.set.get() {
            notified.await;
        }
    }
}

/// Lower-case hex SHA-256.
pub fn sha256_hex(data: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let digest = ring::digest::digest(&ring::digest::SHA256, data);
    let mut out = String::with_capacity(64);
    for b in digest.as_ref() {
        out.push(char::from(HEX[usize::from(b >> 4)]));
        out.push(char::from(HEX[usize::from(b & 15)]));
    }
    out
}

/// GET `url`, following up to `max_redirects` redirects (GitHub release assets redirect to another
/// host); a redirect beyond that is returned with its Location. `headers` are extra
/// "Name: value" lines. `progress(received, total)`: total is 0 when unknown.
pub async fn https_get(
    tls: &Tls,
    url: &str,
    headers: &[&str],
    max_bytes: usize,
    progress: Option<&mut dyn FnMut(usize, usize)>,
    cancel: Option<&Cancel>,
    max_redirects: u32,
) -> HttpsResponse {
    let get = get(tls, url, headers, max_bytes, progress, max_redirects);
    let Some(cancel) = cancel else {
        return get.await;
    };
    tokio::select! {
        biased;
        () = cancel.cancelled() => HttpsResponse { error: Some(HttpsError::Cancelled), ..Default::default() },
        r = get => r,
    }
}

async fn get(
    tls: &Tls,
    url: &str,
    headers: &[&str],
    max_bytes: usize,
    mut progress: Option<&mut dyn FnMut(usize, usize)>,
    max_redirects: u32,
) -> HttpsResponse {
    let mut r = HttpsResponse::default();
    let mut url = url.to_owned();
    let mut hop = 0;
    loop {
        let Some(u) = parse_url(&url) else {
            r.error = Some(HttpsError::BadUrl(url));
            return r;
        };
        let io = match connect(tls, &u).await {
            Ok(io) => io,
            Err(e) => {
                r.error = Some(e);
                return r;
            }
        };
        let follow = hop < max_redirects;
        let conn = Conn::new(io);
        match exchange(conn, &u, headers, max_bytes, follow, &mut progress, &mut r).await {
            Some(next) => {
                url = next;
                hop += 1;
            }
            None => return r,
        }
    }
}

#[derive(Debug, PartialEq)]
pub(crate) struct Url {
    pub host: String,
    pub port: String,
    pub path: String,
}

/// `https://host[:port][/path]`; the path keeps any query.
pub(crate) fn parse_url(url: &str) -> Option<Url> {
    let rest = url.strip_prefix("https://")?;
    let (hostport, path) = match rest.find('/') {
        Some(slash) => rest.split_at(slash),
        None => (rest, "/"),
    };
    let (host, port) = hostport.split_once(':').unwrap_or((hostport, "443"));
    (!host.is_empty()).then(|| Url {
        host: host.into(),
        port: port.into(),
        path: path.into(),
    })
}

/// Location of a redirect from `u`: a path is relative to `u`'s origin.
pub(crate) fn resolve_location(location: String, u: &Url) -> String {
    if !location.starts_with('/') {
        return location;
    }
    let port = if u.port == "443" {
        String::new()
    } else {
        format!(":{}", u.port)
    };
    format!("https://{}{port}{location}", u.host)
}

/// An OS error as strerror(3) words, without std's " (os error N)".
pub(crate) fn os_text(e: &io::Error) -> String {
    let text = e.to_string();
    match e.raw_os_error() {
        Some(code) => match text.strip_suffix(&format!(" (os error {code})")) {
            Some(t) => t.to_owned(),
            None => text,
        },
        None => text,
    }
}

async fn connect(
    tls: &Tls,
    u: &Url,
) -> Result<tokio_rustls::client::TlsStream<Timed<TcpStream>>, HttpsError> {
    let host = &u.host;
    // getaddrinfo's EAI_SERVICE for what the C++ client passed on as a service name.
    let port: u16 = u
        .port
        .parse()
        .map_err(|_| HttpsError::ResolveService(host.clone()))?;
    let addrs = tokio::net::lookup_host((host.as_str(), port))
        .await
        .map_err(|e| HttpsError::Resolve(host.clone(), e))?;
    enum ConnectFailure {
        NoAddress,
        TimedOut,
        Io(io::Error),
    }
    let mut err = ConnectFailure::NoAddress;
    let mut tcp = None;
    for addr in addrs {
        match tokio::time::timeout(CONNECT_TIMEOUT, TcpStream::connect(addr)).await {
            Ok(Ok(s)) => {
                tcp = Some(s);
                break;
            }
            Ok(Err(e)) => err = ConnectFailure::Io(e),
            Err(_) => err = ConnectFailure::TimedOut,
        }
    }
    let tcp = tcp.ok_or_else(|| match err {
        ConnectFailure::NoAddress => HttpsError::ConnectNoAddress(host.clone()),
        ConnectFailure::TimedOut => HttpsError::ConnectTimeout(host.clone()),
        ConnectFailure::Io(e) => HttpsError::Connect(host.clone(), e),
    })?;
    let name = ServerName::try_from(host.clone())
        .map_err(|e| HttpsError::InvalidServerName(host.clone(), e))?;
    tls.connector
        .connect(name, Timed::new(tcp))
        .await
        .map_err(|e| HttpsError::Tls(host.clone(), e))
}

/// OpenSSL's words (X509_verify_cert_error_string) for the common failures, as HA showed them.
fn certificate_text(lang: Language, e: &CertificateError) -> Cow<'static, str> {
    match e {
        CertificateError::Expired | CertificateError::ExpiredContext { .. } => {
            msg::certificate_expired(lang)
        }
        CertificateError::NotValidYet | CertificateError::NotValidYetContext { .. } => {
            msg::certificate_not_yet_valid(lang)
        }
        CertificateError::NotValidForName | CertificateError::NotValidForNameContext { .. } => {
            msg::certificate_wrong_host(lang)
        }
        CertificateError::UnknownIssuer => msg::certificate_unknown_issuer(lang),
        CertificateError::BadSignature => msg::certificate_bad_signature(lang),
        CertificateError::Revoked => msg::certificate_revoked(lang),
        CertificateError::InvalidPurpose | CertificateError::InvalidPurposeContext { .. } => {
            msg::certificate_wrong_purpose(lang)
        }
        other => return Cow::Owned(other.to_string()),
    }
    .into()
}

/// One request on a connected stream. Fills `r` and returns the next URL if the response is a
/// redirect to follow.
async fn exchange<S: AsyncRead + AsyncWrite + Unpin>(
    mut c: Conn<S>,
    u: &Url,
    headers: &[&str],
    max_bytes: usize,
    follow: bool,
    progress: &mut Option<&mut dyn FnMut(usize, usize)>,
    r: &mut HttpsResponse,
) -> Option<String> {
    let mut req = format!(
        "GET {} HTTP/1.1\r\nHost: {}\r\nConnection: close\r\nAccept-Encoding: identity\r\n",
        u.path, u.host
    );
    for h in headers {
        req.push_str(h);
        req.push_str("\r\n");
    }
    req.push_str("\r\n");
    if let Err(e) = c.write_all(req.as_bytes()).await {
        r.error = Some(HttpsError::RequestWrite(e));
        return None;
    }
    let head = match c.read_head().await {
        Ok(head) => head,
        Err(e) => {
            r.error = Some(e);
            return None;
        }
    };
    let head = match parse_head(&head) {
        Some(head) => head,
        None => {
            r.error = Some(HttpsError::BadStatus);
            return None;
        }
    };
    if (300..400).contains(&head.status) && !head.location.is_empty() {
        let location = resolve_location(head.location, u);
        if follow {
            return Some(location);
        }
        r.location = location;
    }
    r.status = head.status;
    if let Err(e) = c
        .read_body(head.length, head.chunked, max_bytes, &mut r.body, progress)
        .await
    {
        r.status = 0;
        r.error = Some(e);
    }
    None
}

#[derive(Debug, PartialEq)]
pub(crate) struct Head {
    pub status: i32,
    pub location: String,
    /// Content-Length; -1 without one.
    pub length: i64,
    pub chunked: bool,
}

/// The response header without its final CRLF CRLF; None = bad status line.
pub(crate) fn parse_head(head: &[u8]) -> Option<Head> {
    let status = parse_status(head)?;
    let mut h = Head {
        status,
        location: String::new(),
        length: -1,
        chunked: false,
    };
    let Some(first) = find(head, b"\r\n") else {
        return Some(h);
    };
    let mut rest = &head[first + 2..];
    loop {
        let (line, next) = match find(rest, b"\r\n") {
            Some(end) => (&rest[..end], Some(&rest[end + 2..])),
            None => (rest, None),
        };
        if let Some(colon) = line.iter().position(|&b| b == b':') {
            let name = line[..colon].to_ascii_lowercase();
            let mut value = &line[colon + 1..];
            while let [b' ' | b'\t', tail @ ..] = value {
                value = tail;
            }
            match name.as_slice() {
                b"location" => h.location = String::from_utf8_lossy(value).into_owned(),
                b"content-length" => h.length = atoll(value),
                b"transfer-encoding" => {
                    h.chunked = find(&value.to_ascii_lowercase(), b"chunked").is_some();
                }
                _ => {}
            }
        }
        match next {
            Some(n) => rest = n,
            None => return Some(h),
        }
    }
}

fn is_c_space(c: u8) -> bool {
    c == b' ' || (b'\t'..=b'\r').contains(&c)
}

/// sscanf(head, "HTTP/%*s %d").
fn parse_status(head: &[u8]) -> Option<i32> {
    let mut s = head.strip_prefix(b"HTTP/")?;
    while let [c, tail @ ..] = s
        && is_c_space(*c)
    {
        s = tail;
    }
    let version = s.iter().take_while(|&&c| !is_c_space(c)).count();
    if version == 0 {
        return None;
    }
    let n = strtol(&s[version..], 10)?;
    Some(n.clamp(i64::from(i32::MIN), i64::from(i32::MAX)) as i32)
}

/// atoll: 0 without digits.
fn atoll(s: &[u8]) -> i64 {
    strtol(s, 10).unwrap_or(0)
}

/// strtoul(s, 16): the size of a chunk; a negative number wraps like the C conversion.
fn chunk_size(s: &[u8]) -> u64 {
    match strtol(s, 16) {
        Some(n) if n < 0 => u64::MAX,
        Some(n) => n as u64,
        None => 0,
    }
}

/// C strtol family: leading whitespace, a sign, for base 16 an optional 0x, then digits; None
/// without digits. Saturates like strtoll.
fn strtol(s: &[u8], radix: u32) -> Option<i64> {
    let mut p = 0;
    while s.get(p).copied().is_some_and(is_c_space) {
        p += 1;
    }
    let neg = s.get(p) == Some(&b'-');
    if matches!(s.get(p), Some(b'-' | b'+')) {
        p += 1;
    }
    if radix == 16
        && s.get(p) == Some(&b'0')
        && matches!(s.get(p + 1), Some(b'x' | b'X'))
        && s.get(p + 2).is_some_and(u8::is_ascii_hexdigit)
    {
        p += 2;
    }
    let start = p;
    let mut n: i64 = 0;
    while let Some(d) = s.get(p).and_then(|&c| char::from(c).to_digit(radix)) {
        n = n
            .saturating_mul(i64::from(radix))
            .saturating_add(i64::from(d));
        p += 1;
    }
    (p > start).then_some(if neg { -n } else { n })
}

fn find(hay: &[u8], needle: &[u8]) -> Option<usize> {
    hay.windows(needle.len()).position(|w| w == needle)
}

/// One connection with buffered reads.
struct Conn<S> {
    io: S,
    buf: Vec<u8>,
}

enum Fill {
    More,
    Closed,
}

impl<S: AsyncRead + AsyncWrite + Unpin> Conn<S> {
    fn new(io: S) -> Self {
        Self {
            io,
            buf: Vec::new(),
        }
    }

    async fn write_all(&mut self, data: &[u8]) -> io::Result<()> {
        self.io.write_all(data).await?;
        self.io.flush().await
    }

    /// Reads more into `buf`.
    async fn fill(&mut self, limit: usize) -> Result<Fill, HttpsError> {
        let old = self.buf.len();
        self.buf.resize(old + limit.min(READ_CHUNK), 0);
        let r = self.io.read(&mut self.buf[old..]).await;
        let n = *r.as_ref().unwrap_or(&0);
        self.buf.truncate(old + n);
        match r {
            Ok(0) => Ok(Fill::Closed),
            Ok(_) => Ok(Fill::More),
            // A close without TLS close_notify ends the stream like a clean close, as on the
            // C++ client's OpenSSL 1.1 (SSL_ERROR_SYSCALL with errno 0).
            Err(e) if e.kind() == io::ErrorKind::UnexpectedEof => Ok(Fill::Closed),
            Err(e) => Err(HttpsError::ResponseRead(e)),
        }
    }

    /// Reads up to the end of the response header and returns the header without it.
    async fn read_head(&mut self) -> Result<Vec<u8>, HttpsError> {
        loop {
            if let Some(end) = find(&self.buf, b"\r\n\r\n") {
                let head = self.buf[..end].to_vec();
                self.buf.drain(..end + 4);
                return Ok(head);
            }
            if self.buf.len() > MAX_HEAD || matches!(self.fill(READ_CHUNK).await?, Fill::Closed) {
                return Err(HttpsError::ClosedInHeader);
            }
        }
    }

    /// More body bytes; the stream ending counts as an error here.
    async fn more(&mut self, limit: usize) -> Result<(), HttpsError> {
        match self.fill(limit).await? {
            Fill::More => Ok(()),
            Fill::Closed => Err(HttpsError::ClosedInBody),
        }
    }

    /// The body (Content-Length, chunked or up to the close) into `out`.
    async fn read_body(
        &mut self,
        length: i64,
        chunked: bool,
        max_bytes: usize,
        out: &mut Vec<u8>,
        progress: &mut Option<&mut dyn FnMut(usize, usize)>,
    ) -> Result<(), HttpsError> {
        if length > 0 && length as u64 > max_bytes as u64 {
            return Err(HttpsError::TooLarge);
        }
        if chunked {
            loop {
                let mut start = 0;
                let eol = loop {
                    let end = self.buf.len().min(MAX_CHUNK_LINE);
                    if let Some(eol) = find(&self.buf[start..end], b"\r\n") {
                        break start + eol;
                    }
                    if end == MAX_CHUNK_LINE {
                        return Err(HttpsError::TooLarge);
                    }
                    // Последний байт может быть началом CRLF на стыке чтений.
                    start = end.saturating_sub(1);
                    self.more(MAX_CHUNK_LINE - end).await?;
                };
                // strtoul reads from the line start on, across whitespace (as the C++ client).
                let n = chunk_size(&self.buf);
                self.buf.drain(..eol + 2);
                if n == 0 {
                    return Ok(());
                }
                if (out.len() as u64).saturating_add(n) > max_bytes as u64 {
                    return Err(HttpsError::TooLarge);
                }
                let n = n as usize;
                while self.buf.len() < n + 2 {
                    self.more(READ_CHUNK).await?;
                }
                out.extend_from_slice(&self.buf[..n]);
                self.buf.drain(..n + 2);
                if let Some(p) = progress {
                    p(out.len(), 0);
                }
            }
        }
        let total = if length > 0 {
            // Bounded by max_bytes above: one allocation for the whole body.
            out.reserve(length as usize);
            length as usize
        } else {
            0
        };
        loop {
            out.append(&mut self.buf);
            if out.len() > max_bytes {
                return Err(HttpsError::TooLarge);
            }
            if let Some(p) = progress {
                p(out.len(), total);
            }
            if length >= 0 && out.len() as u64 >= length as u64 {
                out.truncate(length as usize);
                return Ok(());
            }
            match self.fill(READ_CHUNK).await? {
                Fill::More => {}
                // Without a length the body ends with the connection.
                Fill::Closed if length < 0 => return Ok(()),
                Fill::Closed => return Err(HttpsError::ClosedInBody),
            }
        }
    }
}

/// Each read and each write (including flush / shutdown) waits at most `IO_TIMEOUT`, like the
/// SO_RCVTIMEO / SO_SNDTIMEO of the C++ client: a server that stalls fails the request.
struct Timed<S> {
    io: S,
    read: Deadline,
    write: Deadline,
}

impl<S> Timed<S> {
    fn new(io: S) -> Self {
        Timed {
            io,
            read: Deadline::default(),
            write: Deadline::default(),
        }
    }
}

#[derive(Debug)]
struct IoTimeout;

impl Display for IoTimeout {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(msg::io_timeout(Language::En))
    }
}

impl std::error::Error for IoTimeout {}

fn io_text(lang: Language, e: &io::Error) -> Cow<'static, str> {
    if e.get_ref().is_some_and(|err| err.is::<IoTimeout>()) {
        msg::io_timeout(lang).into()
    } else {
        os_text(e).into()
    }
}

#[derive(Default)]
struct Deadline {
    /// Armed while an operation is pending.
    sleep: Option<Pin<Box<Sleep>>>,
}

impl Deadline {
    fn check<T>(&mut self, cx: &mut Context<'_>, r: Poll<io::Result<T>>) -> Poll<io::Result<T>> {
        if r.is_ready() {
            self.sleep = None;
            return r;
        }
        let sleep = self
            .sleep
            .get_or_insert_with(|| Box::pin(tokio::time::sleep_until(Instant::now() + IO_TIMEOUT)));
        if sleep.as_mut().poll(cx).is_pending() {
            return Poll::Pending;
        }
        self.sleep = None;
        // The C++ client's words for its timeout (strerror(EAGAIN)). Not ErrorKind::WouldBlock:
        // tokio-rustls takes that for "not ready" and would wait without a wakeup.
        Poll::Ready(Err(io::Error::new(io::ErrorKind::TimedOut, IoTimeout)))
    }
}

impl<S: AsyncRead + Unpin> AsyncRead for Timed<S> {
    fn poll_read(
        self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &mut ReadBuf<'_>,
    ) -> Poll<io::Result<()>> {
        let this = self.get_mut();
        let r = Pin::new(&mut this.io).poll_read(cx, buf);
        this.read.check(cx, r)
    }
}

impl<S: AsyncWrite + Unpin> AsyncWrite for Timed<S> {
    fn poll_write(
        self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &[u8],
    ) -> Poll<io::Result<usize>> {
        let this = self.get_mut();
        let r = Pin::new(&mut this.io).poll_write(cx, buf);
        this.write.check(cx, r)
    }

    fn poll_write_vectored(
        self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        bufs: &[io::IoSlice<'_>],
    ) -> Poll<io::Result<usize>> {
        let this = self.get_mut();
        let r = Pin::new(&mut this.io).poll_write_vectored(cx, bufs);
        this.write.check(cx, r)
    }

    fn is_write_vectored(&self) -> bool {
        self.io.is_write_vectored()
    }

    fn poll_flush(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        let this = self.get_mut();
        let r = Pin::new(&mut this.io).poll_flush(cx);
        this.write.check(cx, r)
    }

    fn poll_shutdown(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        let this = self.get_mut();
        let r = Pin::new(&mut this.io).poll_shutdown(cx);
        this.write.check(cx, r)
    }
}

#[cfg(test)]
mod tests;
