//! `voice-policy` — JSON stdin/stdout helper for Home Assistant.
//!
//! HA has no Rust runtime, so the pure decision logic lives in the
//! `pulsar-voice` library and this binary is its only entry point:
//! one request JSON object on stdin, one response JSON object on stdout.
//!
//! Ops:
//! * `{"op":"gate","policy":<object|null>,"agent_id":str,"speaker":str|null,"identity":str|null}`
//!   -> `{"decision":"allow"|"deny"|"ask","reason":str}`
//! * `{"op":"confirm_kind","text":str}` -> `{"kind":"yes"|"no"|null}`
//! * `{"op":"is_fresh","age_secs":number}` -> `{"fresh":bool}`
//! * `{"op":"evaluate","policy":...,"agent_id":str,"speaker":str|null,
//!     "identity":str|null,"pending":<object|null>,"text":str,"now":number}`
//!   -> `{"kind":"execute"|"deny"|"ask"|"denied"|"pending","decision":str,
//!        "reason":str,"original_text":str|null}`
//! * `{"op":"confirm","pending":<object>,"agent_id":str,"text":str,
//!     "speaker":str|null,"policy":<object|null>,"now":number}`
//!   -> `{"status":"confirmed"|"denied"|"pending","original":str|null}`
//! * `{"op":"default_matrix"}` -> `{"matrix":{...}}`
//! * `{"op":"ttl"}` -> `{"ttl":120.0}`
//!
//! `pending` is `{"agent_id":str,"speaker":str|null,"text":str,
//! "expires_at":number}`. Unknown op / bad fields -> `{"error":str}`
//! (exit code 2); HA treats every failure fail-closed as `deny`.

use std::io::Read;

use pulsar_voice::{
    ASK_TTL_SECS, ConfirmationKind, Identity, Pending, PendingStore, TurnKind, confirmation_kind,
    default_matrix, evaluate_turn, is_fresh, parse_policy, policy_gate,
};
use serde_json::{Value, json};

fn err(message: &str) -> Value {
    json!({ "error": message })
}

fn str_field<'a>(req: &'a Value, key: &str) -> Option<&'a str> {
    req.get(key).and_then(Value::as_str)
}

fn opt_str_field<'a>(req: &'a Value, key: &str) -> Result<Option<&'a str>, Value> {
    match req.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(s)) => Ok(Some(s.as_str())),
        _ => Err(err(&format!("field {key} must be a string or null"))),
    }
}

fn f64_field(req: &Value, key: &str) -> Result<f64, Value> {
    req.get(key)
        .and_then(Value::as_f64)
        .ok_or_else(|| err(&format!("field {key} must be a number")))
}

fn identity_field(req: &Value) -> Result<Option<Identity>, Value> {
    match opt_str_field(req, "identity")? {
        None => Ok(None),
        Some(raw) => raw
            .parse::<Identity>()
            .map(Some)
            .map_err(|_| err("unknown identity")),
    }
}

fn policy_field(req: &Value) -> Result<Option<pulsar_voice::Policy>, Value> {
    match req.get("policy") {
        None | Some(Value::Null) => Ok(None),
        Some(value) => parse_policy(value).map_err(|_| err("invalid policy")),
    }
}

fn pending_field(req: &Value, required: bool) -> Result<Option<Pending>, Value> {
    match req.get("pending") {
        None | Some(Value::Null) if !required => Ok(None),
        Some(value) => serde_json::from_value(value.clone())
            .map(Some)
            .map_err(|_| err("invalid pending")),
        _ => Err(err("field pending is required")),
    }
}

fn gate_parts(
    req: &Value,
) -> Result<
    (
        Option<pulsar_voice::Policy>,
        String,
        Option<&str>,
        Option<Identity>,
        Option<&str>,
        Option<&str>,
    ),
    Value,
> {
    let policy = policy_field(req)?;
    let agent_id = str_field(req, "agent_id").ok_or_else(|| err("field agent_id is required"))?;
    let speaker = opt_str_field(req, "speaker")?;
    let identity = identity_field(req)?;
    let profile_id = opt_str_field(req, "profile_id")?;
    let satellite = opt_str_field(req, "satellite")?;
    Ok((
        policy,
        agent_id.to_string(),
        speaker,
        identity,
        profile_id,
        satellite,
    ))
}

fn handle(req: &Value) -> (Value, i32) {
    let Some(op) = str_field(req, "op") else {
        return (err("field op is required"), 2);
    };
    let result: Result<Value, Value> = (|| match op {
        "gate" => {
            let (policy, agent_id, speaker, identity, profile_id, satellite) = gate_parts(req)?;
            let (decision, reason) = policy_gate(
                policy.as_ref(),
                &agent_id,
                speaker,
                identity,
                profile_id,
                satellite,
            );
            Ok(json!({ "decision": decision.as_str(), "reason": reason }))
        }
        "confirm_kind" => {
            let text = str_field(req, "text").ok_or_else(|| err("field text is required"))?;
            let kind = match confirmation_kind(text) {
                Some(ConfirmationKind::Yes) => Some("yes"),
                Some(ConfirmationKind::No) => Some("no"),
                None => None,
            };
            Ok(json!({ "kind": kind }))
        }
        "is_fresh" => Ok(json!({ "fresh": is_fresh(f64_field(req, "age_secs")?) })),
        "evaluate" => {
            let (policy, agent_id, speaker, identity, profile_id, satellite) = gate_parts(req)?;
            let pending = pending_field(req, false)?;
            let text = str_field(req, "text").ok_or_else(|| err("field text is required"))?;
            let now = f64_field(req, "now")?;
            let outcome = evaluate_turn(
                policy.as_ref(),
                &agent_id,
                speaker,
                identity,
                profile_id,
                satellite,
                pending.as_ref(),
                text,
                now,
            );
            Ok(json!({
                "kind": match outcome.kind {
                    TurnKind::Execute => "execute",
                    TurnKind::Deny => "deny",
                    TurnKind::Ask => "ask",
                    TurnKind::Denied => "denied",
                    TurnKind::Pending => "pending",
                },
                "decision": outcome.decision.as_str(),
                "reason": outcome.reason,
                "original_text": outcome.original_text,
            }))
        }
        "confirm" => {
            let Some(pending) = pending_field(req, true)? else {
                return Err(err("field pending is required"));
            };
            let agent_id =
                str_field(req, "agent_id").ok_or_else(|| err("field agent_id is required"))?;
            let text = str_field(req, "text").ok_or_else(|| err("field text is required"))?;
            let speaker = opt_str_field(req, "speaker")?;
            let policy = policy_field(req)?;
            let identity = identity_field(req)?;
            let profile_id = opt_str_field(req, "profile_id")?;
            let satellite = opt_str_field(req, "satellite")?;
            let now = f64_field(req, "now")?;
            let mut store = PendingStore::new();
            store.insert("conv", pending);
            let (status, original) = store.confirm(
                "conv",
                agent_id,
                text,
                speaker,
                satellite,
                policy.as_ref(),
                identity,
                profile_id,
                now,
            );
            Ok(json!({ "status": status, "original": original }))
        }
        "default_matrix" => Ok(json!({ "matrix": default_matrix() })),
        "ttl" => Ok(json!({ "ttl": ASK_TTL_SECS })),
        _ => Err(err("unknown op")),
    })();
    match result {
        Ok(value) => (value, 0),
        Err(value) => (value, 2),
    }
}

fn main() {
    let mut input = String::new();
    if std::io::stdin().read_to_string(&mut input).is_err() {
        println!("{}", err("stdin read failed"));
        std::process::exit(2);
    }
    let parsed: Result<Value, _> = serde_json::from_str(input.trim());
    let (response, code) = match parsed {
        Ok(req) if req.is_object() => handle(&req),
        Ok(_) => (err("request must be a JSON object"), 2),
        Err(_) => (err("invalid JSON request"), 2),
    };
    println!("{response}");
    std::process::exit(code);
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const AGENT: &str = "assist_satellite.kitchen_midi_assist_satellite";

    fn policy_json() -> Value {
        json!({
            "drafts": {
                "Owner Name": {"role": "owner", "assistants": [AGENT]},
                "Guest Name": {"role": "guest", "assistants": [AGENT]},
            },
            "matrix": {
                "owner": {"conversations": "allow"},
                "guest": {"conversations": "allow"},
            },
        })
    }

    #[test]
    fn gate_owner_and_unknown() {
        let (resp, code) = handle(&json!({
            "op": "gate", "policy": policy_json(), "agent_id": AGENT,
            "speaker": "Owner Name", "identity": "turn",
        }));
        assert_eq!(code, 0);
        assert_eq!(resp["decision"], "allow");
        let (resp, _) = handle(&json!({
            "op": "gate", "policy": policy_json(), "agent_id": "nope",
            "speaker": "Owner Name", "identity": "turn",
        }));
        assert_eq!(resp["decision"], "deny");
    }

    #[test]
    fn gate_null_policy_is_open() {
        let (resp, code) = handle(&json!({
            "op": "gate", "policy": null, "agent_id": AGENT, "speaker": null, "identity": null,
        }));
        assert_eq!(code, 0);
        assert_eq!(resp["decision"], "allow");
    }

    #[test]
    fn confirm_kind_and_freshness() {
        let (resp, _) = handle(&json!({ "op": "confirm_kind", "text": "Подтверждаю!" }));
        assert_eq!(resp["kind"], "yes");
        let (resp, _) = handle(&json!({ "op": "confirm_kind", "text": "включи свет" }));
        assert_eq!(resp["kind"], Value::Null);
        let (resp, _) = handle(&json!({ "op": "is_fresh", "age_secs": 30.0 }));
        assert_eq!(resp["fresh"], true);
        let (resp, _) = handle(&json!({ "op": "is_fresh", "age_secs": 61.0 }));
        assert_eq!(resp["fresh"], false);
    }

    #[test]
    fn evaluate_pending_first() {
        let pending = json!({
            "agent_id": AGENT, "speaker": "Guest Name",
            "text": "открой дверь", "expires_at": 200.0,
        });
        let (resp, code) = handle(&json!({
            "op": "evaluate", "policy": policy_json(), "agent_id": AGENT,
            "speaker": "Owner Name", "identity": "turn", "pending": pending,
            "text": "включи свет", "now": 100.0,
        }));
        assert_eq!(code, 0);
        assert_eq!(resp["kind"], "pending");
        let pending = json!({
            "agent_id": AGENT, "speaker": "Guest Name",
            "text": "открой дверь", "expires_at": 200.0,
        });
        let (resp, _) = handle(&json!({
            "op": "evaluate", "policy": policy_json(), "agent_id": AGENT,
            "speaker": "Owner Name", "identity": "turn", "pending": pending,
            "text": "подтверждаю", "now": 100.0,
        }));
        assert_eq!(resp["kind"], "execute");
        assert_eq!(resp["original_text"], "открой дверь");
    }

    #[test]
    fn bad_requests_error() {
        let (resp, code) = handle(&json!({ "op": "wat" }));
        assert_eq!(code, 2);
        assert!(resp["error"].is_string());
        let (resp, code) = handle(&json!({ "op": "gate", "agent_id": AGENT }));
        assert_eq!(code, 0); // policy omitted -> open gate
        assert_eq!(resp["decision"], "allow");
    }

    #[test]
    fn ttl_and_default_matrix() {
        let (resp, _) = handle(&json!({ "op": "ttl" }));
        assert_eq!(resp["ttl"], 120.0);
        let (resp, _) = handle(&json!({ "op": "default_matrix" }));
        assert_eq!(resp["matrix"]["owner"]["conversations"], "allow");
        assert_eq!(resp["matrix"]["guest"]["climate"], "deny");
    }

    #[test]
    fn malformed_policy_errors_and_stale_confirm_pending() {
        let (resp, code) = handle(&json!({
            "op": "gate", "policy": false, "agent_id": AGENT,
            "speaker": "Owner Name", "identity": "turn",
        }));
        assert_eq!(code, 2);
        assert!(resp["error"].is_string());
        let pending = json!({
            "agent_id": AGENT, "speaker": "Guest Name",
            "text": "открой дверь", "expires_at": 200.0,
        });
        let (resp, _) = handle(&json!({
            "op": "confirm", "pending": pending, "agent_id": AGENT,
            "text": "подтверждаю", "speaker": "Owner Name",
            "identity": "stale", "policy": policy_json(), "now": 100.0,
        }));
        assert_eq!(resp["status"], "pending");
    }
}
