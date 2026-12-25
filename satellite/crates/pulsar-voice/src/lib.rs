//! Voice rights policy engine: pure decision logic for Hermes Alice Studio.
//!
//! Ported 1:1 from the Python gate in `src/studio/resonode/voice_speakers.py`
//! (HA keeps only HA concerns: Store, WebSocket, speaker resolution glue).
//! Home Assistant passes the published policy JSON, the recognised speaker
//! and the identity source; this crate decides `allow` / `deny` / `ask`,
//! classifies confirmation utterances and owns the pending-ask state.
//!
//! Identity sources:
//! * `fresh` / `turn`: a voice was recognised just before this turn (`turn`:
//!   Pulsar `current_profile` validated against this Assist context). The
//!   draft for exactly that voice must bind `agent_id`; an unregistered
//!   voice falls back to the explicit guest policy.
//! * `stale`: a Speaker sensor exists but its value is older than the
//!   freshness window, so the identity is not trusted; guest policy applies.
//! * `error`: identity lookup failed technically; fail closed.
//! * `none`: no biometry support (no Speaker sensor); legacy any-draft check.
//! With no published policy or no drafts the gate is open (pre-save).

use std::collections::{BTreeMap, HashMap};

use serde::{Deserialize, Serialize};

/// Roles known to the policy.
pub const ROLES: [&str; 4] = ["owner", "admin", "user", "guest"];

/// Capabilities governed by the role-permission matrix.
pub const CAPABILITIES: [&str; 8] = [
    "lights",
    "climate",
    "media",
    "locks",
    "doors",
    "security",
    "music",
    "conversations",
];

/// Modes a capability may take in the matrix.
pub const MODES: [&str; 3] = ["deny", "ask", "allow"];

/// Default role-permission matrix (mirrors `DEFAULT_MATRIX` in Python).
pub fn default_matrix() -> BTreeMap<String, BTreeMap<String, String>> {
    let mut matrix: BTreeMap<String, BTreeMap<String, String>> = BTreeMap::new();
    for cap in CAPABILITIES {
        matrix
            .entry("owner".to_string())
            .or_default()
            .insert(cap.to_string(), "allow".to_string());
    }
    for cap in CAPABILITIES {
        let mode = if matches!(cap, "locks" | "doors" | "security") {
            "ask"
        } else {
            "allow"
        };
        matrix
            .entry("admin".to_string())
            .or_default()
            .insert(cap.to_string(), mode.to_string());
    }
    for cap in CAPABILITIES {
        let mode = if matches!(cap, "locks" | "doors" | "security") {
            "deny"
        } else {
            "allow"
        };
        matrix
            .entry("user".to_string())
            .or_default()
            .insert(cap.to_string(), mode.to_string());
    }
    for cap in CAPABILITIES {
        let mode = if matches!(cap, "climate" | "locks" | "doors" | "security") {
            "deny"
        } else {
            "allow"
        };
        matrix
            .entry("guest".to_string())
            .or_default()
            .insert(cap.to_string(), mode.to_string());
    }
    matrix
}

/// One voice's binding: a role and the assistants it may use.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Draft {
    /// Display name of the voice; set when the storage key is a profile id.
    #[serde(default)]
    pub name: Option<String>,
    #[serde(default)]
    pub role: Option<String>,
    #[serde(default)]
    pub assistants: Vec<String>,
    /// Stable Pulsar profile ids bound to this draft (PR #131). When set,
    /// a turn with a known `profile_id` matches only its own draft, so two
    /// profiles sharing a display name never inherit each other's rights.
    #[serde(default)]
    pub profile_ids: Vec<String>,
}

/// Published voice policy: drafts by voice name, matrix by role.
#[derive(Debug, Clone, PartialEq, Eq, Default, Serialize, Deserialize)]
pub struct Policy {
    #[serde(default)]
    pub drafts: BTreeMap<String, Draft>,
    #[serde(default)]
    pub matrix: BTreeMap<String, BTreeMap<String, String>>,
}

/// Parse a policy from the HA-published JSON value. `Ok(None)` when the
/// value is `null` (no published policy yet); `Err(())` for any malformed
/// value, so a corrupt policy fails closed instead of opening the gate.
pub fn parse_policy(value: &serde_json::Value) -> Result<Option<Policy>, ()> {
    if value.is_null() {
        return Ok(None);
    }
    serde_json::from_value(value.clone())
        .map(Some)
        .map_err(|_| ())
}

/// Identity source for a turn.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Identity {
    Fresh,
    Turn,
    Stale,
    None,
    Error,
}

impl std::str::FromStr for Identity {
    type Err = ();

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        match s {
            "fresh" => Ok(Self::Fresh),
            "turn" => Ok(Self::Turn),
            "stale" => Ok(Self::Stale),
            "none" => Ok(Self::None),
            "error" => Ok(Self::Error),
            _ => Err(()),
        }
    }
}

impl Identity {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Fresh => "fresh",
            Self::Turn => "turn",
            Self::Stale => "stale",
            Self::None => "none",
            Self::Error => "error",
        }
    }
}

/// Gate decision for one conversation agent.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Decision {
    Allow,
    Deny,
    Ask,
}

impl Decision {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Allow => "allow",
            Self::Deny => "deny",
            Self::Ask => "ask",
        }
    }
}

fn draft_for<'a>(
    drafts: &'a BTreeMap<String, Draft>,
    speaker: &str,
    profile_id: Option<&str>,
) -> Option<(&'a str, &'a Draft)> {
    let wanted = speaker.trim().to_lowercase();
    if wanted.is_empty() {
        return None;
    }
    let name_matches = |key: &str, draft: &Draft| {
        key.trim().to_lowercase() == wanted
            || draft
                .name
                .as_deref()
                .is_some_and(|n| n.trim().to_lowercase() == wanted)
    };
    // A stable profile id wins over the display name. The storage key is
    // the profile id when known; then any draft listing it in
    // `profile_ids`; only then a legacy name-only draft (no profile
    // bindings), so two profiles sharing a display name never inherit
    // each other's rights.
    if let Some(pid) = profile_id.filter(|p| !p.trim().is_empty()) {
        if let Some(found) = drafts.iter().find(|(key, _)| key.as_str() == pid) {
            return Some((found.0.as_str(), found.1));
        }
        if let Some(found) = drafts
            .iter()
            .find(|(_, draft)| draft.profile_ids.iter().any(|p| p == pid))
        {
            return Some((found.0.as_str(), found.1));
        }
        return drafts
            .iter()
            .find(|(key, draft)| name_matches(key, draft) && draft.profile_ids.is_empty())
            .map(|(key, draft)| (key.as_str(), draft));
    }
    drafts
        .iter()
        .find(|(key, draft)| name_matches(key, draft))
        .map(|(key, draft)| (key.as_str(), draft))
}

fn conversations_mode<'a>(
    matrix: &'a BTreeMap<String, BTreeMap<String, String>>,
    role: Option<&str>,
) -> Option<&'a str> {
    let row = role.and_then(|r| matrix.get(r))?;
    let mode = row.get("conversations")?;
    if MODES.contains(&mode.as_str()) {
        Some(mode)
    } else {
        None
    }
}

fn mode_decision(mode: Option<&str>, who: &str) -> (Decision, String) {
    match mode {
        Some("allow") => (Decision::Allow, format!("{who} допущен к ассистенту.")),
        Some("deny") => (Decision::Deny, format!("Разговоры запрещены для {who}.")),
        Some("ask") => (
            Decision::Ask,
            format!("Для {who} требуется подтверждение владельца."),
        ),
        // Unknown or missing mode: fail closed, never open the gate.
        _ => (
            Decision::Deny,
            format!("Режим не задан или некорректен для {who}."),
        ),
    }
}

/// Binding test for one draft: when the physical column is known, the
/// draft must bind that `assist_satellite.*` id (published assistants
/// always keep the satellite id next to the pipeline conversation
/// agent), so two columns sharing one conversation agent stay
/// separated. Without a column, fall back to the conversation agent.
fn bound(draft: &Draft, agent_id: &str, satellite: Option<&str>) -> bool {
    match satellite.filter(|s| !s.trim().is_empty()) {
        Some(satellite_id) => draft.assistants.iter().any(|a| a == satellite_id),
        None => draft.assistants.iter().any(|a| a == agent_id),
    }
}

fn guest_decision(
    drafts: &BTreeMap<String, Draft>,
    matrix: &BTreeMap<String, BTreeMap<String, String>>,
    agent_id: &str,
    satellite: Option<&str>,
    prefix: &str,
) -> (Decision, String) {
    for draft in drafts.values() {
        if draft.role.as_deref() == Some("guest") && bound(draft, agent_id, satellite) {
            let (decision, reason) =
                mode_decision(conversations_mode(matrix, Some("guest")), "гостя");
            return (decision, format!("{prefix} {reason}"));
        }
    }
    (
        Decision::Deny,
        format!("{prefix} Ассистент не назначен гостю."),
    )
}

/// Enforce the published voice policy for one conversation agent.
///
/// With no published policy or no drafts the gate is open (pre-save).
/// `identity == None` defaults to `fresh` when a speaker is known, else `none`.
/// `satellite` is the physical `assist_satellite.*` id of the column
/// speaking this turn; when given, bindings are tested against it.
pub fn policy_gate(
    policy: Option<&Policy>,
    agent_id: &str,
    speaker: Option<&str>,
    identity: Option<Identity>,
    profile_id: Option<&str>,
    satellite: Option<&str>,
) -> (Decision, String) {
    let Some(policy) = policy else {
        return (Decision::Allow, "Политика не задана.".to_string());
    };
    if policy.drafts.is_empty() {
        return (Decision::Allow, "Назначения голосов не заданы.".to_string());
    }
    let identity = identity.unwrap_or(if speaker.is_some_and(|s| !s.trim().is_empty()) {
        Identity::Fresh
    } else {
        Identity::None
    });
    match identity {
        Identity::Error => (
            Decision::Deny,
            "Не удалось определить говорящего.".to_string(),
        ),
        Identity::Fresh | Identity::Turn => {
            let Some(speaker) = speaker.filter(|s| !s.trim().is_empty()) else {
                return guest_decision(
                    &policy.drafts,
                    &policy.matrix,
                    agent_id,
                    satellite,
                    "Голос не распознан:",
                );
            };
            let Some((_, draft)) = draft_for(&policy.drafts, speaker, profile_id) else {
                return guest_decision(
                    &policy.drafts,
                    &policy.matrix,
                    agent_id,
                    satellite,
                    &format!("Голос «{speaker}» не зарегистрирован:"),
                );
            };
            if !bound(draft, agent_id, satellite) {
                return (
                    Decision::Deny,
                    format!("Ассистент не назначен голосу «{speaker}»."),
                );
            }
            let who = match draft.role.as_deref() {
                Some(role) => format!("роли {role}"),
                None => "роли".to_string(),
            };
            mode_decision(
                conversations_mode(&policy.matrix, draft.role.as_deref()),
                &who,
            )
        }
        Identity::Stale => guest_decision(
            &policy.drafts,
            &policy.matrix,
            agent_id,
            satellite,
            "Распознавание устарело:",
        ),
        Identity::None => {
            if !policy.matrix.is_empty()
                && policy
                    .matrix
                    .values()
                    .all(|row| row.get("conversations").is_some_and(|m| m == "deny"))
            {
                return (
                    Decision::Deny,
                    "Разговоры запрещены для всех ролей.".to_string(),
                );
            }
            if policy
                .drafts
                .values()
                .any(|d| bound(d, agent_id, satellite))
            {
                (
                    Decision::Allow,
                    "Биометрия не поддерживается: ассистент назначен хотя бы одному голосу."
                        .to_string(),
                )
            } else {
                (
                    Decision::Deny,
                    "Биометрия не поддерживается: ассистент не назначен ни одному голосу."
                        .to_string(),
                )
            }
        }
    }
}

/// Freshness window for a Speaker sensor value: `-5 <= age <= 60` seconds
/// (tolerates clock skew). `age_secs` is `now - last_changed`.
pub fn is_fresh(age_secs: f64) -> bool {
    (-5.0..=60.0).contains(&age_secs)
}

/// Confirmation classification for an utterance.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ConfirmationKind {
    Yes,
    No,
}

/// Classify a confirmation utterance: `yes`, `no` or `None`.
///
/// Token-based, case-folded, ё→е, punctuation stripped. A bare affirmation
/// uses only allowed filler plus «подтвер»* (or a single bare yes). A
/// leading or pre-«подтвер» negation cancels; any other token (e.g.
/// «включи свет») is not a confirmation at all.
pub fn confirmation_kind(text: &str) -> Option<ConfirmationKind> {
    let norm: String = text
        .replace(['ё', 'Ё'], "е")
        .to_lowercase()
        .chars()
        .filter(|ch| {
            !matches!(
                ch,
                '.' | ',' | '!' | '?' | ':' | ';' | '«' | '»' | '"' | '\'' | '(' | ')'
            )
        })
        .collect();
    let tokens: Vec<&str> = norm.split_whitespace().collect();
    if tokens.is_empty() {
        return None;
    }
    if tokens.len() == 1 && matches!(tokens[0], "нет" | "не" | "отмена" | "стоп" | "отменить")
    {
        return Some(ConfirmationKind::No);
    }
    if matches!(tokens[0], "не" | "нет" | "ни") {
        return Some(ConfirmationKind::No);
    }
    if let Some(confirm_idx) = tokens.iter().position(|tok| tok.starts_with("подтвер")) {
        if tokens[..confirm_idx].contains(&"не") {
            return Some(ConfirmationKind::No);
        }
        if tokens[confirm_idx + 1..].contains(&"не") {
            return None;
        }
        const FILLER: [&str; 14] = [
            "да",
            "ага",
            "ок",
            "окей",
            "хорошо",
            "конечно",
            "угу",
            "ладно",
            "пожалуйста",
            "вперед",
            "согласен",
            "согласна",
            "точно",
            "правильно",
        ];
        if tokens
            .iter()
            .all(|tok| tok.starts_with("подтвер") || FILLER.contains(tok))
        {
            return Some(ConfirmationKind::Yes);
        }
        return None;
    }
    if tokens.len() == 1
        && matches!(
            tokens[0],
            "да" | "ага" | "ок" | "окей" | "хорошо" | "конечно" | "угу" | "ладно"
        )
    {
        return Some(ConfirmationKind::Yes);
    }
    None
}

/// Pending `ask` request: the original text waits for owner confirmation.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Pending {
    pub agent_id: String,
    #[serde(default)]
    pub speaker: Option<String>,
    #[serde(default)]
    pub satellite: Option<String>,
    pub text: String,
    pub expires_at: f64,
}

/// In-memory pending-ask store keyed by conversation id.
#[derive(Debug, Default)]
pub struct PendingStore {
    entries: HashMap<String, Pending>,
}

impl PendingStore {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn insert(&mut self, conv_id: &str, pending: Pending) {
        self.entries.insert(conv_id.to_string(), pending);
    }

    /// Remember the original request until the owner confirms it.
    pub fn set(
        &mut self,
        conv_id: &str,
        agent_id: &str,
        speaker: Option<&str>,
        satellite: Option<&str>,
        text: &str,
        now: f64,
    ) {
        let text = text.trim();
        if conv_id.is_empty() || text.is_empty() {
            return;
        }
        self.entries.insert(
            conv_id.to_string(),
            Pending {
                agent_id: agent_id.to_string(),
                speaker: speaker.map(str::to_string),
                satellite: satellite.map(str::to_string),
                text: text.to_string(),
                expires_at: now + ASK_TTL_SECS,
            },
        );
    }

    /// Current pending request for `conv_id`, or `None` when absent/expired.
    pub fn get(&mut self, conv_id: &str, now: f64) -> Option<&Pending> {
        if self
            .entries
            .get(conv_id)
            .is_some_and(|p| p.expires_at <= now)
        {
            self.entries.remove(conv_id);
            return None;
        }
        self.entries.get(conv_id)
    }

    pub fn pop(&mut self, conv_id: &str) -> Option<Pending> {
        self.entries.remove(conv_id)
    }

    /// Check this turn against a pending ask request.
    ///
    /// Returns `(status, original_text)` with status `"confirmed"`, `"denied"`
    /// or `"pending"`. Negation cancels unconditionally. With `policy` given,
    /// only a draft with role `"owner"` for the confirming speaker confirms;
    /// without it, the confirming speaker must match the speaker stored at
    /// ask time (both known) — same speaker is not automatically owner.
    /// Non-confirmation turns leave the pending request untouched.
    pub fn confirm(
        &mut self,
        conv_id: &str,
        agent_id: &str,
        text: &str,
        speaker: Option<&str>,
        satellite: Option<&str>,
        policy: Option<&Policy>,
        identity: Option<Identity>,
        profile_id: Option<&str>,
        now: f64,
    ) -> (&'static str, Option<String>) {
        let Some(pending) = self.get(conv_id, now).cloned() else {
            return ("pending", None);
        };
        if pending.agent_id != agent_id {
            return ("pending", None);
        }
        // A pending request belongs to the column that asked it: a
        // confirmation from another satellite (same conversation/agent)
        // must not consume it. When the stored satellite is known but the
        // current turn has none, fail closed and keep waiting (the column
        // cannot be proven). Only a legacy pending without a stored
        // satellite keeps the old behaviour.
        if let Some(stored) = pending
            .satellite
            .as_deref()
            .filter(|v| !v.trim().is_empty())
        {
            match satellite.filter(|v| !v.trim().is_empty()) {
                Some(current) if current == stored => {}
                _ => return ("pending", None),
            }
        }
        let Some(kind) = confirmation_kind(text) else {
            return ("pending", None);
        };
        if kind == ConfirmationKind::No {
            self.pop(conv_id);
            return ("denied", None);
        }
        if let Some(policy) = policy {
            // Owner confirmation must be bound to this turn
            // (`current_profile`): a previous sensor reading (`fresh`) or
            // any degraded identity must not confirm on its own.
            if identity != Some(Identity::Turn) {
                return ("pending", None);
            }
            let Some(speaker) = speaker else {
                return ("pending", None);
            };
            let confirmed = draft_for(&policy.drafts, speaker, profile_id)
                .is_some_and(|(_, draft)| draft.role.as_deref() == Some("owner"));
            if !confirmed {
                return ("pending", None);
            }
        } else {
            // Without a policy, a `yes` only counts from a trusted identity
            // of this turn: stale/none/error names must not confirm on a
            // previous reading.
            if matches!(
                identity,
                Some(Identity::Stale | Identity::None | Identity::Error)
            ) {
                return ("pending", None);
            }
            let stored = pending.speaker.as_deref();
            let current = speaker;
            if stored.is_none_or(|s| s.trim().is_empty())
                || current.is_none_or(|s| s.trim().is_empty())
                || stored.unwrap().trim().to_lowercase() != current.unwrap().trim().to_lowercase()
            {
                return ("pending", None);
            }
        }
        self.pop(conv_id);
        ("confirmed", Some(pending.text))
    }
}

/// TTL for a pending `ask` request, seconds.
pub const ASK_TTL_SECS: f64 = 120.0;

/// Outcome of one voice turn after the Rust gate.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TurnKind {
    /// Run the backend (possibly with the restored original text).
    Execute,
    /// Refuse the agent.
    Deny,
    /// Need owner confirmation; store a pending request for `text`.
    Ask,
    /// Pending request was cancelled by negation.
    Denied,
    /// A confirmation is still pending; nothing executes yet.
    Pending,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TurnOutcome {
    pub kind: TurnKind,
    /// Gate decision that produced this outcome (`allow`/`deny`/`ask`).
    pub decision: Decision,
    pub reason: String,
    /// Original request text when a confirmation was accepted.
    pub original_text: Option<String>,
}

/// Pending-first turn evaluation: while a confirmation is pending for this
/// agent, nothing executes until the owner confirms the saved request.
/// `pending` is the current request for the conversation (if any); on
/// `Ask` the caller stores a new pending request, on `Denied`/`Execute`
/// (confirmed) it clears the old one, on `Pending` it keeps it.
pub fn evaluate_turn(
    policy: Option<&Policy>,
    agent_id: &str,
    speaker: Option<&str>,
    identity: Option<Identity>,
    profile_id: Option<&str>,
    satellite: Option<&str>,
    pending: Option<&Pending>,
    text: &str,
    now: f64,
) -> TurnOutcome {
    let _ = now;
    if let Some(pending) = pending.filter(|p| p.expires_at > now && p.agent_id == agent_id) {
        let mut store = PendingStore::new();
        store.entries.insert("conv".to_string(), pending.clone());
        let (status, original) = store.confirm(
            "conv", agent_id, text, speaker, satellite, policy, identity, profile_id, now,
        );
        return match status {
            "denied" => TurnOutcome {
                kind: TurnKind::Denied,
                decision: Decision::Deny,
                reason: "Запрос отменён.".to_string(),
                original_text: None,
            },
            "confirmed" => {
                let (decision, reason) =
                    policy_gate(policy, agent_id, speaker, identity, profile_id, satellite);
                if decision == Decision::Deny {
                    TurnOutcome {
                        kind: TurnKind::Deny,
                        decision,
                        reason,
                        original_text: None,
                    }
                } else {
                    TurnOutcome {
                        kind: TurnKind::Execute,
                        decision,
                        reason,
                        original_text: original,
                    }
                }
            }
            _ => TurnOutcome {
                kind: TurnKind::Pending,
                decision: Decision::Ask,
                reason: "Требуется подтверждение владельца. Скажите «подтверждаю».".to_string(),
                original_text: None,
            },
        };
    }
    let (decision, reason) =
        policy_gate(policy, agent_id, speaker, identity, profile_id, satellite);
    let kind = match decision {
        Decision::Allow => TurnKind::Execute,
        Decision::Deny => TurnKind::Deny,
        Decision::Ask => TurnKind::Ask,
    };
    TurnOutcome {
        kind,
        decision,
        reason,
        original_text: None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const AGENT: &str = "assist_satellite.kitchen_midi_assist_satellite";
    const OTHER: &str = "assist_satellite.other";

    fn policy() -> Policy {
        serde_json::from_value(json!({
            "drafts": {
                "Owner Name": {"role": "owner", "assistants": [AGENT, OTHER]},
                "Guest Name": {"role": "guest", "assistants": [AGENT]},
            },
            "matrix": {
                "owner": {"conversations": "allow"},
                "guest": {"conversations": "allow"},
            },
        }))
        .unwrap()
    }

    fn gate(p: &Policy, agent: &str, speaker: Option<&str>, id: Option<Identity>) -> Decision {
        policy_gate(Some(p), agent, speaker, id, None, None).0
    }

    #[test]
    fn owner_and_guest_bound_per_person() {
        let p = policy();
        assert_eq!(
            gate(&p, AGENT, Some("Owner Name"), Some(Identity::Fresh)),
            Decision::Allow
        );
        assert_eq!(
            gate(&p, "nope", Some("Owner Name"), Some(Identity::Fresh)),
            Decision::Deny
        );
        assert_eq!(
            gate(&p, AGENT, Some("Guest Name"), Some(Identity::Fresh)),
            Decision::Allow
        );
        assert_eq!(
            gate(&p, OTHER, Some("Guest Name"), Some(Identity::Fresh)),
            Decision::Deny
        );
        assert_eq!(
            gate(&p, AGENT, Some("  guest name "), Some(Identity::Fresh)),
            Decision::Allow
        );
    }

    #[test]
    fn unknown_fresh_uses_guest_policy() {
        let p = policy();
        assert_eq!(
            gate(&p, AGENT, Some("Stranger"), Some(Identity::Fresh)),
            Decision::Allow
        );
        assert_eq!(
            gate(&p, OTHER, Some("Stranger"), Some(Identity::Fresh)),
            Decision::Deny
        );
        let mut no_guest = policy();
        no_guest.drafts.remove("Guest Name");
        assert_eq!(
            gate(&no_guest, AGENT, Some("Stranger"), Some(Identity::Fresh)),
            Decision::Deny
        );
        let mut deny = policy();
        deny.matrix
            .get_mut("guest")
            .unwrap()
            .insert("conversations".to_string(), "deny".to_string());
        assert_eq!(
            gate(&deny, AGENT, Some("Stranger"), Some(Identity::Fresh)),
            Decision::Deny
        );
        let mut ask = policy();
        ask.matrix
            .get_mut("guest")
            .unwrap()
            .insert("conversations".to_string(), "ask".to_string());
        assert_eq!(
            gate(&ask, AGENT, Some("Stranger"), Some(Identity::Fresh)),
            Decision::Ask
        );
    }

    #[test]
    fn role_modes_override_binding() {
        let mut p = policy();
        p.matrix
            .get_mut("guest")
            .unwrap()
            .insert("conversations".to_string(), "deny".to_string());
        assert_eq!(
            gate(&p, AGENT, Some("Guest Name"), Some(Identity::Fresh)),
            Decision::Deny
        );
        let mut p = policy();
        p.matrix
            .get_mut("owner")
            .unwrap()
            .insert("conversations".to_string(), "ask".to_string());
        assert_eq!(
            gate(&p, AGENT, Some("Owner Name"), Some(Identity::Fresh)),
            Decision::Ask
        );
    }

    #[test]
    fn open_when_no_policy_or_no_drafts() {
        assert_eq!(
            policy_gate(
                None,
                AGENT,
                Some("Owner Name"),
                Some(Identity::Fresh),
                None,
                None
            )
            .0,
            Decision::Allow
        );
        let p = Policy::default();
        assert_eq!(
            gate(&p, AGENT, Some("Owner Name"), Some(Identity::Fresh)),
            Decision::Allow
        );
    }

    #[test]
    fn stale_and_none_and_error() {
        let p = policy();
        assert_eq!(
            gate(&p, AGENT, Some("Owner Name"), Some(Identity::Stale)),
            Decision::Allow
        );
        assert_eq!(
            gate(&p, OTHER, Some("Owner Name"), Some(Identity::Stale)),
            Decision::Deny
        );
        assert_eq!(gate(&p, AGENT, None, Some(Identity::None)), Decision::Allow);
        assert_eq!(gate(&p, "nope", None, Some(Identity::None)), Decision::Deny);
        assert_eq!(gate(&p, AGENT, None, Some(Identity::Error)), Decision::Deny);
        let mut all_deny = policy();
        all_deny
            .matrix
            .get_mut("owner")
            .unwrap()
            .insert("conversations".to_string(), "deny".to_string());
        all_deny
            .matrix
            .get_mut("guest")
            .unwrap()
            .insert("conversations".to_string(), "deny".to_string());
        assert_eq!(
            gate(&all_deny, AGENT, None, Some(Identity::None)),
            Decision::Deny
        );
    }

    #[test]
    fn turn_identity_matches_fresh() {
        let p = policy();
        assert_eq!(
            gate(&p, AGENT, Some("Owner Name"), Some(Identity::Turn)),
            Decision::Allow
        );
        assert_eq!(
            gate(&p, "nope", Some("Owner Name"), Some(Identity::Turn)),
            Decision::Deny
        );
        assert_eq!(gate(&p, AGENT, None, Some(Identity::Turn)), Decision::Allow);
    }

    #[test]
    fn freshness_window() {
        assert!(is_fresh(-5.0));
        assert!(is_fresh(0.0));
        assert!(is_fresh(60.0));
        assert!(!is_fresh(-5.1));
        assert!(!is_fresh(60.1));
    }

    #[test]
    fn confirmation_token_rules() {
        assert_eq!(confirmation_kind("включи свет, подтверждаю"), None);
        assert_eq!(
            confirmation_kind("Подтверждаю, пожалуйста"),
            Some(ConfirmationKind::Yes)
        );
        assert_eq!(
            confirmation_kind("Подтверждаю!"),
            Some(ConfirmationKind::Yes)
        );
        assert_eq!(
            confirmation_kind("Не подтверждаю!"),
            Some(ConfirmationKind::No)
        );
        assert_eq!(confirmation_kind("да"), Some(ConfirmationKind::Yes));
        assert_eq!(confirmation_kind("нет"), Some(ConfirmationKind::No));
        assert_eq!(confirmation_kind("подтверждаю, но не включай"), None);
        assert_eq!(
            confirmation_kind("нет, подтверждаю"),
            Some(ConfirmationKind::No)
        );
        assert_eq!(
            confirmation_kind("Подтверждаю"),
            Some(ConfirmationKind::Yes)
        );
        assert_eq!(confirmation_kind("включи свет"), None);
    }

    #[test]
    fn pending_confirm_flow() {
        let p = policy();
        let mut store = PendingStore::new();
        store.set(
            "conv-1",
            AGENT,
            Some("Owner Name"),
            None,
            "включи свет",
            100.0,
        );
        assert!(store.get("conv-1", 100.0).is_some());
        assert_eq!(
            store.confirm(
                "conv-1",
                AGENT,
                "включи свет",
                Some("Owner Name"),
                None,
                None,
                None,
                None,
                100.0
            ),
            ("pending", None)
        );
        assert!(store.get("conv-1", 100.0).is_some());
        assert_eq!(
            store.confirm(
                "conv-1",
                OTHER,
                "подтверждаю",
                Some("Owner Name"),
                None,
                None,
                None,
                None,
                100.0
            ),
            ("pending", None)
        );
        assert_eq!(
            store.confirm(
                "conv-1",
                AGENT,
                "Не подтверждаю!",
                Some("Owner Name"),
                None,
                None,
                None,
                None,
                100.0
            ),
            ("denied", None)
        );
        assert!(store.get("conv-1", 100.0).is_none());

        store.set(
            "conv-2",
            AGENT,
            Some("Owner Name"),
            None,
            "открой дверь",
            100.0,
        );
        assert_eq!(
            store.confirm(
                "conv-2",
                AGENT,
                "подтверждаю",
                Some("Guest Name"),
                None,
                None,
                None,
                None,
                100.0
            ),
            ("pending", None)
        );
        assert!(store.get("conv-2", 100.0).is_some());
        assert_eq!(
            store.confirm(
                "conv-2",
                AGENT,
                "Подтверждаю!",
                Some("owner name"),
                None,
                None,
                None,
                None,
                100.0
            ),
            ("confirmed", Some("открой дверь".to_string()))
        );
        assert!(store.get("conv-2", 100.0).is_none());

        // Owner rule with policy: guest cannot confirm, owner can.
        store.set(
            "conv-6",
            AGENT,
            Some("Guest Name"),
            None,
            "открой дверь",
            100.0,
        );
        assert_eq!(
            store.confirm(
                "conv-6",
                AGENT,
                "подтверждаю",
                Some("Guest Name"),
                None,
                Some(&p),
                None,
                None,
                100.0
            ),
            ("pending", None)
        );
        assert!(store.get("conv-6", 100.0).is_some());
        // A previous sensor reading (fresh) does not confirm on its own.
        assert_eq!(
            store.confirm(
                "conv-6",
                AGENT,
                "подтверждаю",
                Some("Owner Name"),
                None,
                Some(&p),
                Some(Identity::Fresh),
                None,
                100.0
            ),
            ("pending", None)
        );
        assert!(store.get("conv-6", 100.0).is_some());
        // Only a turn-bound identity confirms.
        assert_eq!(
            store.confirm(
                "conv-6",
                AGENT,
                "подтверждаю",
                Some("Owner Name"),
                None,
                Some(&p),
                Some(Identity::Turn),
                None,
                100.0
            ),
            ("confirmed", Some("открой дверь".to_string()))
        );
        // Expired pending is gone.
        store.set(
            "conv-9",
            AGENT,
            Some("Owner Name"),
            None,
            "включи свет",
            100.0,
        );
        assert!(store.get("conv-9", 100.0 + ASK_TTL_SECS).is_none());
    }

    #[test]
    fn evaluate_turn_pending_first() {
        let p = policy();
        let pending = Pending {
            agent_id: AGENT.to_string(),
            speaker: Some("Guest Name".to_string()),
            satellite: None,
            text: "открой дверь".to_string(),
            expires_at: 200.0,
        };
        // New command while pending: stays pending, does not execute.
        let out = evaluate_turn(
            Some(&p),
            AGENT,
            Some("Owner Name"),
            Some(Identity::Turn),
            None,
            None,
            Some(&pending),
            "включи свет",
            100.0,
        );
        assert_eq!(out.kind, TurnKind::Pending);
        // Owner confirmation executes the original request.
        let out = evaluate_turn(
            Some(&p),
            AGENT,
            Some("Owner Name"),
            Some(Identity::Turn),
            None,
            None,
            Some(&pending),
            "подтверждаю",
            100.0,
        );
        assert_eq!(out.kind, TurnKind::Execute);
        assert_eq!(out.original_text.as_deref(), Some("открой дверь"));
        // Negation cancels.
        let out = evaluate_turn(
            Some(&p),
            AGENT,
            Some("Owner Name"),
            Some(Identity::Turn),
            None,
            None,
            Some(&pending),
            "нет",
            100.0,
        );
        assert_eq!(out.kind, TurnKind::Denied);
        // No pending: plain gate.
        let out = evaluate_turn(
            Some(&p),
            AGENT,
            Some("Owner Name"),
            Some(Identity::Turn),
            None,
            None,
            None,
            "включи свет",
            100.0,
        );
        assert_eq!(out.kind, TurnKind::Execute);
    }

    #[test]
    fn malformed_policy_is_error_not_open() {
        assert!(parse_policy(&serde_json::json!(false)).is_err());
        assert!(parse_policy(&serde_json::json!("owner")).is_err());
        assert!(parse_policy(&serde_json::json!({ "drafts": 3 })).is_err());
        assert_eq!(parse_policy(&serde_json::Value::Null), Ok(None));
        assert!(parse_policy(&serde_json::json!({ "drafts": {}, "matrix": {} })).is_ok());
    }

    #[test]
    fn unknown_mode_fails_closed() {
        let mut p = policy();
        p.matrix
            .get_mut("guest")
            .unwrap()
            .insert("conversations".to_string(), "denny".to_string());
        assert_eq!(
            gate(&p, AGENT, Some("Guest Name"), Some(Identity::Fresh)),
            Decision::Deny
        );
        let mut p = policy();
        p.matrix.get_mut("owner").unwrap().remove("conversations");
        assert_eq!(
            gate(&p, AGENT, Some("Owner Name"), Some(Identity::Fresh)),
            Decision::Deny
        );
    }

    #[test]
    fn stale_identity_cannot_confirm() {
        let p = policy();
        let mut store = PendingStore::new();
        store.set(
            "conv-stale",
            AGENT,
            Some("Guest Name"),
            None,
            "открой дверь",
            100.0,
        );
        assert_eq!(
            store.confirm(
                "conv-stale",
                AGENT,
                "подтверждаю",
                Some("Owner Name"),
                None,
                Some(&p),
                Some(Identity::Stale),
                None,
                100.0
            ),
            ("pending", None)
        );
        assert!(store.get("conv-stale", 100.0).is_some());
        assert_eq!(
            store.confirm(
                "conv-stale",
                AGENT,
                "подтверждаю",
                Some("Owner Name"),
                None,
                Some(&p),
                Some(Identity::Turn),
                None,
                100.0
            ),
            ("confirmed", Some("открой дверь".to_string()))
        );
    }

    #[test]
    fn pending_belongs_to_its_satellite() {
        let p = policy();
        let mut store = PendingStore::new();
        store.set(
            "conv-sat",
            AGENT,
            Some("Guest Name"),
            Some("assist_satellite.kitchen"),
            "открой дверь",
            100.0,
        );
        // Confirmation from another column does not consume the pending.
        assert_eq!(
            store.confirm(
                "conv-sat",
                AGENT,
                "подтверждаю",
                Some("Owner Name"),
                Some("assist_satellite.bedroom"),
                Some(&p),
                Some(Identity::Turn),
                None,
                100.0
            ),
            ("pending", None)
        );
        assert!(store.get("conv-sat", 100.0).is_some());
        // Same column confirms.
        assert_eq!(
            store.confirm(
                "conv-sat",
                AGENT,
                "подтверждаю",
                Some("Owner Name"),
                Some("assist_satellite.kitchen"),
                Some(&p),
                Some(Identity::Turn),
                None,
                100.0
            ),
            ("confirmed", Some("открой дверь".to_string()))
        );
    }
}

#[cfg(test)]
mod profile_id_tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn profile_id_disambiguates_same_name() {
        let p: Policy = serde_json::from_value(json!({
            "drafts": {
                "Глеб": {
                    "role": "owner", "assistants": ["agent-a"], "profile_ids": ["pid-owner"]
                },
            },
            "matrix": { "owner": { "conversations": "allow" } },
        }))
        .unwrap();
        // Same display name, other profile id: not the owner's draft.
        assert_eq!(
            policy_gate(
                Some(&p),
                "agent-a",
                Some("Глеб"),
                Some(Identity::Turn),
                Some("pid-other"),
                None
            )
            .0,
            Decision::Deny
        );
        // Own profile id: allowed.
        assert_eq!(
            policy_gate(
                Some(&p),
                "agent-a",
                Some("Глеб"),
                Some(Identity::Turn),
                Some("pid-owner"),
                None
            )
            .0,
            Decision::Allow
        );
        // Legacy draft without profile_ids still matches by name.
        let legacy: Policy = serde_json::from_value(json!({
            "drafts": { "Глеб": { "role": "owner", "assistants": ["agent-a"] } },
            "matrix": { "owner": { "conversations": "allow" } },
        }))
        .unwrap();
        assert_eq!(
            policy_gate(
                Some(&legacy),
                "agent-a",
                Some("Глеб"),
                Some(Identity::Turn),
                Some("pid-any"),
                None
            )
            .0,
            Decision::Allow
        );
    }
    #[test]
    fn profile_id_keyed_draft_matches_by_key_and_name() {
        // Storage key is the profile id; the display name lives in `name`.
        let p: Policy = serde_json::from_value(json!({
            "drafts": {
                "pid-owner": {
                    "name": "Глеб", "role": "owner",
                    "assistants": ["agent-a", "assist_satellite.kitchen"],
                    "profile_ids": ["pid-owner"]
                },
                "pid-guest": {
                    "name": "Глеб", "role": "guest",
                    "assistants": ["agent-a", "assist_satellite.kitchen"],
                    "profile_ids": ["pid-guest"]
                },
            },
            "matrix": {
                "owner": { "conversations": "allow" },
                "guest": { "conversations": "allow" },
            },
        }))
        .unwrap();
        assert_eq!(
            policy_gate(
                Some(&p),
                "agent-a",
                Some("Глеб"),
                Some(Identity::Turn),
                Some("pid-owner"),
                None
            )
            .0,
            Decision::Allow
        );
        // Same display name, guest profile: guest draft, not the owner's.
        assert_eq!(
            policy_gate(
                Some(&p),
                "agent-a",
                Some("Глеб"),
                Some(Identity::Turn),
                Some("pid-guest"),
                None
            )
            .0,
            Decision::Allow
        );
        // Unknown id for the shared name: no legacy draft -> guest policy
        // (the guest draft binds this agent, so guest mode applies).
        assert_eq!(
            policy_gate(
                Some(&p),
                "agent-a",
                Some("Глеб"),
                Some(Identity::Turn),
                Some("pid-unknown"),
                None
            )
            .0,
            Decision::Allow
        );
        // Satellite separation: owner bound only to kitchen column.
        let only_kitchen: Policy = serde_json::from_value(json!({
            "drafts": {
                "pid-owner": {
                    "name": "Глеб", "role": "owner",
                    "assistants": ["agent-a", "assist_satellite.kitchen"],
                    "profile_ids": ["pid-owner"]
                },
            },
            "matrix": { "owner": { "conversations": "allow" } },
        }))
        .unwrap();
        assert_eq!(
            policy_gate(
                Some(&only_kitchen),
                "agent-a",
                Some("Глеб"),
                Some(Identity::Turn),
                Some("pid-owner"),
                Some("assist_satellite.kitchen")
            )
            .0,
            Decision::Allow
        );
        // Same shared conversation agent, other column: denied.
        assert_eq!(
            policy_gate(
                Some(&only_kitchen),
                "agent-a",
                Some("Глеб"),
                Some(Identity::Turn),
                Some("pid-owner"),
                Some("assist_satellite.bedroom")
            )
            .0,
            Decision::Deny
        );
        // Without satellite info the agent binding still applies.
        assert_eq!(
            policy_gate(
                Some(&only_kitchen),
                "agent-a",
                Some("Глеб"),
                Some(Identity::Turn),
                Some("pid-owner"),
                None
            )
            .0,
            Decision::Allow
        );
    }
    #[test]
    fn pending_bound_to_satellite() {
        let p: Policy = serde_json::from_value(json!({
            "drafts": {
                "Owner Name": {"role": "owner", "assistants": ["agent-a"]},
                "Guest Name": {"role": "guest", "assistants": ["agent-a"]},
            },
            "matrix": {
                "owner": {"conversations": "allow"},
                "guest": {"conversations": "allow"},
            },
        }))
        .unwrap();
        let mut store = PendingStore::new();
        store.set(
            "conv",
            "agent-a",
            Some("Guest Name"),
            Some("assist_satellite.kitchen"),
            "включи свет",
            1000.0,
        );
        // Confirmation from another column must not consume the pending.
        assert_eq!(
            store.confirm(
                "conv",
                "agent-a",
                "подтверждаю",
                Some("Owner Name"),
                Some("assist_satellite.bedroom"),
                Some(&p),
                Some(Identity::Turn),
                None,
                1001.0,
            ),
            ("pending", None)
        );
        // Stored satellite known but the confirming turn has none: the
        // column cannot be proven, so fail closed and keep waiting.
        assert_eq!(
            store.confirm(
                "conv",
                "agent-a",
                "подтверждаю",
                Some("Owner Name"),
                None,
                Some(&p),
                Some(Identity::Turn),
                None,
                1001.0,
            ),
            ("pending", None)
        );
        // The owner's confirmation from the asking column executes it.
        assert_eq!(
            store.confirm(
                "conv",
                "agent-a",
                "подтверждаю",
                Some("Owner Name"),
                Some("assist_satellite.kitchen"),
                Some(&p),
                Some(Identity::Turn),
                None,
                1001.0,
            ),
            ("confirmed", Some("включи свет".to_string()))
        );
    }
}
