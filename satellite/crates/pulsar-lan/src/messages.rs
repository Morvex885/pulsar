pulsar_core::messages! {
    arbiter_listening(port: u16, station: &str) {
        Ru => "arbiter: слушаю UDP-порт :{port} под именем «{station}»",
        En => "arbiter: listening on udp :{port} as '{station}'"
    }
    arbiter_send(err: impl std::fmt::Display) {
        Ru => "arbiter: ошибка sendto: {err}",
        En => "arbiter: sendto: {err}"
    }
    arbiter_receive(err: impl std::fmt::Display) {
        Ru => "arbiter: ошибка recv: {err}",
        En => "arbiter: recv: {err}"
    }
    arbiter_claim(kind: impl std::fmt::Debug, station: &str, wake: &str, busy: u8, level: impl std::fmt::Display) {
        Ru => "arbiter: заявка {kind:?} от {station} wake={wake} busy={busy} level={level}",
        En => "arbiter: {kind:?} claim from {station} wake={wake} busy={busy} level={level}"
    }
    arbiter_unavailable(what: impl std::fmt::Display, err: impl std::fmt::Display) {
        Ru => "arbiter: {what}: {err}; станция отвечает без арбитража",
        En => "arbiter: {what}: {err}; this station answers without arbitration"
    }
    socket_create {
        Ru => "создание сокета",
        En => "socket"
    }
    socket_bind_port(port: u16) {
        Ru => "привязка к порту :{port}",
        En => "bind :{port}"
    }
    mdns_no_netlink(err: impl std::fmt::Display) {
        Ru => "mdns: rtnetlink недоступен ({err}); опрос каждые 30 с",
        En => "mdns: rtnetlink unavailable ({err}); relying on the 30 s poll"
    }
    mdns_announce_only(err: impl std::fmt::Display) {
        Ru => "mdns: не удалось привязаться к порту :5353 ({err}); только объявления",
        En => "mdns: bind :5353 failed ({err}); announcing only"
    }
    mdns_advertise(instance: &str, port: u16) {
        Ru => "mdns: объявляю {instance}, порт {port}",
        En => "mdns: advertising {instance} port {port}"
    }
    mdns_too_many(service: &str) {
        Ru => "mdns: слишком много служб, {service} не объявляется",
        En => "mdns: too many services, {service} not advertised"
    }
    mdns_send(err: impl std::fmt::Display) {
        Ru => "mdns: ошибка sendto: {err}",
        En => "mdns: sendto: {err}"
    }
    mdns_receive(err: impl std::fmt::Display) {
        Ru => "mdns: ошибка recv: {err}",
        En => "mdns: recv: {err}"
    }
    mdns_interface(name: &str, addr: impl std::fmt::Display) {
        Ru => "mdns: использую интерфейс {name}, адрес {addr}",
        En => "mdns: using {name} {addr}"
    }
    mdns_no_address {
        Ru => "mdns: нет подходящего адреса IPv4",
        En => "mdns: no usable IPv4 address"
    }
    mdns_join_failed(iface: &str, err: impl std::fmt::Display) {
        Ru => "mdns: ошибка IP_ADD_MEMBERSHIP на {iface}: {err}",
        En => "mdns: IP_ADD_MEMBERSHIP on {iface}: {err}"
    }
    mdns_joined(iface: &str) {
        Ru => "mdns: вступил в группу multicast на {iface}",
        En => "mdns: joined the multicast group on {iface}"
    }
    mdns_select_interface_failed(err: impl std::fmt::Display) {
        Ru => "mdns: ошибка IP_MULTICAST_IF: {err}",
        En => "mdns: IP_MULTICAST_IF: {err}"
    }
    socket_bind {
        Ru => "привязка сокета",
        En => "bind"
    }
    mdns_socket_failure(what: &str, err: impl std::fmt::Display) {
        Ru => "mdns: {what}: {err}",
        En => "mdns: {what}: {err}"
    }
}
