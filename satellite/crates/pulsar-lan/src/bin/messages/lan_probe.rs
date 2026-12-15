pulsar_core::messages! {
    usage {
        Ru => "Использование:\n  lan_probe mdns <host> <service> <port> <seconds> [txt...]\n  lan_probe claim <station> <port> <wake> <level> [busy]\n  lan_probe claim-on-peer <station> <port> <wake> <level> [timeout_s=60] [delay_ms=0]\n  lan_probe listen <port> <seconds>",
        En => "usage:\n  lan_probe mdns <host> <service> <port> <seconds> [txt...]\n  lan_probe claim <station> <port> <wake> <level> [busy]\n  lan_probe claim-on-peer <station> <port> <wake> <level> [timeout_s=60] [delay_ms=0]\n  lan_probe listen <port> <seconds>"
    }
    runtime(e: impl std::fmt::Display) {
        Ru => "среда выполнения Tokio: {e}",
        En => "tokio runtime: {e}"
    }
    claim(id: u64, station: &str, wake: &str, busy: u8, level: f32) {
        Ru => "заявка {id}: {station} wake={wake} busy={busy} level={level:.1}",
        En => "claim {id}: {station} wake={wake} busy={busy} level={level:.1}"
    }
    waiting_claim(timeout_s: u64, port: u16) {
        Ru => "жду заявку другой станции {timeout_s} с на UDP-порту :{port}",
        En => "waiting {timeout_s} s for a peer claim on udp :{port}"
    }
    no_peer_claim {
        Ru => "нет заявки от другой станции",
        En => "no peer claim"
    }
    peer(claim: impl std::fmt::Display) {
        Ru => "другая станция: {claim}",
        En => "peer {claim}"
    }
    claim_after(id: u64, delay_ms: u64, station: &str, wake: &str, level: f32) {
        Ru => "заявка {id} через {delay_ms} мс: {station} wake={wake} busy=0 level={level:.1}",
        En => "claim {id} after {delay_ms} ms: {station} wake={wake} busy=0 level={level:.1}"
    }
    listening(port: u16, seconds: u64) {
        Ru => "слушаю UDP-порт :{port} в течение {seconds} с",
        En => "listening on udp :{port} for {seconds} s"
    }
    claim_observed(ms: u128, claim: impl std::fmt::Display) {
        Ru => "+{ms} мс {claim}",
        En => "+{ms} ms {claim}"
    }
    claim_count(n: usize) {
        Ru => "число заявок: {n}",
        En => "{n} claims"
    }
    advertising(ip: impl std::fmt::Display, seconds: u64) {
        Ru => "mdns: объявляю адрес {ip} в течение {seconds} с",
        En => "mdns: advertising address {ip} for {seconds} s"
    }
    no_address(seconds: u64) {
        Ru => "mdns: пока нет подходящего адреса IPv4; отвечаю в течение {seconds} с",
        En => "mdns: no usable IPv4 address yet; answering for {seconds} s"
    }
    answered(name: &str, qtype: impl std::fmt::Display, from: impl std::fmt::Display, reply: &str) {
        Ru => "ответ на запрос {name} {qtype} от {from}: {reply}",
        En => "answered {name} {qtype} from {from}: {reply}"
    }
    goodbye(n: usize) {
        Ru => "mdns: число ответов на запросы: {n}; отправляю прощальное объявление",
        En => "mdns: {n} questions answered, sending goodbye"
    }
    peer_after(ms: u128, claim: impl std::fmt::Display) {
        Ru => "другая станция через {ms} мс после своей заявки: {claim}",
        En => "peer +{ms} ms after own claim: {claim}"
    }
    decided(claim_id: u64, ms: u128, outcome: &str, best: impl std::fmt::Display, peers: usize) {
        Ru => "Решение по заявке {claim_id} (+{ms} мс): {outcome} best={best} peers={peers}",
        En => "Decided claim {claim_id} (+{ms} ms): {outcome} best={best} peers={peers}"
    }
    no_decision {
        Ru => "решение не получено",
        En => "no decision"
    }
    won {
        Ru => "победа",
        En => "won"
    }
    lost {
        Ru => "проигрыш",
        En => "lost"
    }
    legacy_unicast {
        Ru => "одноадресный ответ (совместимость)",
        En => "legacy unicast"
    }
    unicast {
        Ru => "одноадресный ответ (QU)",
        En => "unicast (QU)"
    }
    multicast {
        Ru => "групповой ответ",
        En => "multicast"
    }
}
