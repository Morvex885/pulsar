//! Отпечатки привязаны к пространству модели, а не к имени станции или человека.
use ring::rand::{SecureRandom, SystemRandom};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::fs::{self, File, OpenOptions};
use std::io::{self, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

pub const EMBEDDING_DIM: usize = 512;
pub const MAX_NAME_CHARS: usize = 32;
const MAX_PROFILES: usize = 1024;
pub(super) type Result<T, E = &'static str> = std::result::Result<T, E>;

#[must_use]
pub fn valid_name(name: &str) -> bool {
    !name.is_empty()
        && name.trim() == name
        && name.chars().count() <= MAX_NAME_CHARS
        && !name.chars().any(char::is_control)
        && !["unknown", "unavailable"]
            .iter()
            .any(|v| name.eq_ignore_ascii_case(v))
}

pub(super) fn new_id() -> Result<String> {
    let mut bytes = [0; 16];
    SystemRandom::new()
        .fill(&mut bytes)
        .map_err(|_| "unavailable")?;
    Ok(format!("{:032x}", u128::from_be_bytes(bytes)))
}

fn valid_id(id: &str) -> bool {
    id.len() == 32
        && id
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

fn directory(path: &Path) -> &Path {
    path.parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."))
}

fn cleanup_interrupted_save(path: &Path) -> io::Result<()> {
    let dir = directory(path);
    let entries = match fs::read_dir(dir) {
        Ok(entries) => entries,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(()),
        Err(e) => return Err(e),
    };
    let mut removed = false;
    for entry in entries {
        let entry = entry?;
        let name = entry.file_name();
        let name = Path::new(&name);
        // Временное имя записи — только <основа галереи>.<поколение>.
        if Some(name.as_os_str()) != path.file_name()
            && name.file_stem() == path.file_stem()
            && name
                .extension()
                .and_then(|ext| ext.to_str())
                .is_some_and(valid_id)
            && entry.file_type()?.is_file()
        {
            fs::remove_file(dir.join(name))?;
            removed = true;
        }
    }
    if removed {
        File::open(dir)?.sync_all()?;
    }
    Ok(())
}

pub(super) fn normalized(mut v: Vec<f32>) -> Option<Vec<f32>> {
    let norm = cosine(&v, &v).sqrt();
    if !norm.is_finite() || norm <= f32::EPSILON {
        return None;
    }
    for x in &mut v {
        *x /= norm;
    }
    Some(v)
}
pub(super) fn cosine(a: &[f32], b: &[f32]) -> f32 {
    a.iter().zip(b).map(|(x, y)| x * y).sum()
}

#[derive(Clone, Debug, PartialEq)]
pub struct Match {
    pub id: String,
    pub name: String,
    pub revision: u64,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Profile {
    id: String,
    name: String,
    revision: u64,
    origin: bool,
    embedding: Vec<f32>,
}
impl Profile {
    fn validate(&mut self) -> Result<()> {
        if !valid_name(&self.name)
            || self.revision == 0
            || !valid_id(&self.id)
            || self.embedding.len() != EMBEDDING_DIM
        {
            return Err("invalid");
        }
        self.embedding = normalized(std::mem::take(&mut self.embedding)).ok_or("invalid")?;
        Ok(())
    }
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Gallery {
    version: u32,
    space: String,
    profiles: Vec<Profile>,
    #[serde(skip)]
    generation: String,
}

impl Gallery {
    pub fn load(path: &Path, space: &str) -> Result<Self> {
        cleanup_interrupted_save(path).map_err(|_| "storage")?;
        let mut g: Self = match fs::read(path) {
            Ok(data) => serde_json::from_slice(&data).map_err(|_| "storage")?,
            Err(e) if e.kind() == io::ErrorKind::NotFound => {
                return Ok(Self {
                    version: 1,
                    space: space.into(),
                    profiles: Vec::new(),
                    generation: new_id()?,
                });
            }
            Err(_) => return Err("storage"),
        };
        if g.space != space || g.version != 1 {
            return Err("storage");
        }
        let mut names = std::collections::HashSet::new();
        let mut ids = std::collections::HashSet::new();
        for p in &mut g.profiles {
            p.validate().map_err(|_| "storage")?;
            if !names.insert(p.name.to_lowercase()) || !ids.insert(&p.id) {
                return Err("storage");
            }
        }
        g.generation = new_id()?;
        Ok(g)
    }
    fn fresh_id(&self) -> Result<String> {
        loop {
            let id = new_id()?;
            if self.index(&id).is_err() {
                return Ok(id);
            }
        }
    }
    fn index(&self, id: &str) -> Result<usize> {
        self.profiles
            .iter()
            .position(|p| p.id == id)
            .ok_or("not_found")
    }
    fn by_name(&self, name: &str) -> Option<usize> {
        let key = name.to_lowercase();
        self.profiles
            .iter()
            .position(|p| p.name.to_lowercase() == key)
    }
    fn save(&mut self, path: &Path, commit: impl FnOnce() -> bool) -> Result<()> {
        let generation = new_id()?;
        let tmp = path.with_extension(&generation);
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&tmp)
            .map_err(|_| "storage")?;
        let mut write = || -> io::Result<()> {
            let mut buf = io::BufWriter::new(&mut file);
            serde_json::to_writer(&mut buf, self)?;
            buf.flush()?;
            drop(buf);
            file.sync_all()
        };
        let saved = write().map_err(|_| "storage").and_then(|()| {
            // До rename отмена записи не должна менять галерею на диске.
            if !commit() {
                return Err("stale");
            }
            fs::rename(&tmp, path).map_err(|_| "storage")
        });
        if let Err(e) = saved {
            let _ = fs::remove_file(tmp);
            return Err(e);
        }
        // После rename откатывать только память нельзя: на диске уже новая галерея.
        if let Err(e) = File::open(directory(path)).and_then(|f| f.sync_all()) {
            log::warn!("speakers.conf fsync: {e}");
        }
        self.generation = generation;
        Ok(())
    }
    fn change(
        &mut self,
        path: &Path,
        at: Option<usize>,
        new: Option<Profile>,
        commit: impl FnOnce() -> bool,
    ) -> Result<()> {
        let old = at.map(|i| self.profiles.remove(i));
        let add = new.is_some();
        self.profiles.extend(new);
        if let Err(e) = self.save(path, commit) {
            if add {
                self.profiles.pop();
            }
            if let Some((i, p)) = at.zip(old) {
                self.profiles.insert(i, p);
            }
            return Err(e);
        }
        Ok(())
    }
    pub fn is_empty(&self) -> bool {
        self.profiles.is_empty()
    }
    pub fn status(&self, offset: usize) -> Result<Value> {
        let rows = self.profiles.get(offset..).ok_or("invalid")?;
        let profiles: Vec<_> = rows
            .iter()
            .take(32)
            .map(|p| {
                json!({
                    "id": p.id, "name": p.name, "revision": p.revision,
                    "origin": p.origin,
                })
            })
            .collect();
        Ok(json!({
            "space": self.space,
            "generation": self.generation,
            "profiles": profiles,
            "next_offset": (rows.len() > 32).then(|| offset + 32),
        }))
    }
    pub fn validate_start(
        &self,
        name: &str,
        replace: Option<(&str, u64)>,
    ) -> Result<Option<usize>> {
        if !valid_name(name) {
            return Err("invalid");
        }
        let at = replace
            .map(|(id, revision)| self.checked(id, revision, true))
            .transpose()?;
        if let Some(i) = at
            && self.profiles[i].name != name
        {
            return Err("conflict");
        }
        if self.by_name(name) != at {
            return Err("conflict");
        }
        if at.is_none() && self.profiles.len() >= MAX_PROFILES {
            return Err("storage");
        }
        Ok(at)
    }
    pub fn record_if(
        &mut self,
        path: &Path,
        name: &str,
        replace: Option<(&str, u64)>,
        embedding: Vec<f32>,
        commit: impl FnOnce() -> bool,
    ) -> Result<()> {
        // Подтверждение относится к конкретной ревизии, а не только к имени и ID.
        let at = self.validate_start(name, replace)?;
        let (id, revision) = if let Some(i) = at {
            let p = &self.profiles[i];
            (p.id.clone(), p.revision.checked_add(1).ok_or("conflict")?)
        } else {
            (self.fresh_id()?, 1)
        };
        let mut p = Profile {
            id,
            name: name.into(),
            revision,
            origin: true,
            embedding,
        };
        p.validate()?;
        self.change(path, at, Some(p), commit)
    }
    fn checked(&self, id: &str, revision: u64, origin: bool) -> Result<usize> {
        let i = self.index(id)?;
        let p = &self.profiles[i];
        if p.origin != origin {
            return Err("conflict");
        }
        if p.revision != revision {
            return Err("stale");
        }
        Ok(i)
    }
    pub fn remove(&mut self, path: &Path, id: &str, revision: u64, origin: bool) -> Result<()> {
        let i = self.checked(id, revision, origin)?;
        self.change(path, Some(i), None, || true)
    }
    pub fn rename(&mut self, path: &Path, id: &str, revision: u64, name: String) -> Result<()> {
        let i = self.checked(id, revision, true)?;
        if !valid_name(&name) {
            return Err("invalid");
        }
        if self.by_name(&name).is_some_and(|j| j != i) {
            return Err("conflict");
        }
        let p = &mut self.profiles[i];
        p.revision = revision.checked_add(1).ok_or("conflict")?;
        let old = std::mem::replace(&mut p.name, name);
        if let Err(e) = self.save(path, || true) {
            self.profiles[i].name = old;
            self.profiles[i].revision = revision;
            return Err(e);
        }
        Ok(())
    }
    pub fn export(&self, id: &str, revision: u64) -> Result<Value> {
        let p = &self.profiles[self.checked(id, revision, true)?];
        Ok(
            json!({"space":self.space,"id":id,"revision":revision,"name":p.name,"embedding":p.embedding}),
        )
    }
    pub fn import(
        &mut self,
        path: &Path,
        space: &str,
        id: String,
        name: String,
        revision: u64,
        embedding: Vec<f32>,
    ) -> Result<()> {
        if space != self.space {
            return Err("unsupported");
        }
        let mut p = Profile {
            id,
            name,
            revision,
            embedding,
            origin: false,
        };
        p.validate()?;
        let at = self.index(&p.id).ok();
        if at.is_none() && self.profiles.len() >= MAX_PROFILES {
            return Err("storage");
        }
        if self.by_name(&p.name).is_some_and(|i| Some(i) != at) {
            return Err("conflict");
        }
        if let Some(i) = at {
            let old = &self.profiles[i];
            if old.origin {
                return Err("conflict");
            }
            if old.revision >= revision {
                return Err("stale");
            }
        }
        self.change(path, at, Some(p), || true)
    }
    fn closest(&self, embedding: &[f32], threshold: f32, margin: f32) -> Option<&Profile> {
        let mut best = None;
        let mut high = f32::NEG_INFINITY;
        let mut next = high;
        for p in &self.profiles {
            let score = cosine(embedding, &p.embedding);
            if score > high {
                next = high;
                high = score;
                best = Some(p);
            } else {
                next = next.max(score);
            }
        }
        best.filter(|_| high >= threshold && high - next >= margin)
    }

    pub fn identify(&self, embedding: &[f32], threshold: f32) -> Option<Match> {
        self.closest(embedding, threshold, 0.10).map(|p| Match {
            id: p.id.clone(),
            name: p.name.clone(),
            revision: p.revision,
        })
    }

    // При сниженном пороге нельзя выдавать имя даже в подсказке к записи.
    pub fn resembles_other(&self, embedding: &[f32], replace: Option<&str>) -> bool {
        self.closest(embedding, 0.66, 0.02)
            .is_some_and(|p| Some(p.id.as_str()) != replace)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn v(c: f32) -> Vec<f32> {
        let mut v = vec![0.; 512];
        v[0] = c;
        v[1] = (1. - c * c).sqrt();
        v
    }
    #[test]
    fn lifecycle() {
        let dir = std::env::temp_dir().join(new_id().unwrap());
        fs::create_dir(&dir).unwrap();
        let path = dir.join("speakers.conf");
        fs::write(path.with_extension("tmp"), "old").unwrap();
        let mut g = Gallery::load(&path, "s").unwrap();
        assert!(g.is_empty());
        for name in ["", " a", "x\n", "Unknown", "unavailable", &"а".repeat(33)] {
            assert!(!valid_name(name));
        }
        g.record_if(&path, "Ева", None, v(1.), || true).unwrap();
        assert!(g.record_if(&path, "ева", None, v(0.), || true).is_err());
        assert_eq!(
            std::os::unix::fs::PermissionsExt::mode(&fs::metadata(&path).unwrap().permissions())
                & 0o777,
            0o600
        );
        assert!(g.identify(&v(0.749), 0.75).is_none());
        assert!(g.identify(&v(0.79), 0.804).is_none());
        assert!(g.identify(&v(0.79), 0.774).is_some());
        assert!(g.resembles_other(&v(0.74), None));
        let id = g.identify(&v(0.75), 0.75).unwrap().id;
        assert!(!g.resembles_other(&v(0.74), Some(&id)));
        g.record_if(&path, "B", None, v(0.91), || true).unwrap();
        assert!(g.identify(&v(1.), 0.774).is_none());
        let fail = dir.join("missing/file");
        assert!(g.remove(&fail, &id, 1, true).is_err());
        assert!(
            g.record_if(&fail, "Ева", Some((&id, 1)), v(0.), || true)
                .is_err()
        );
        assert!(g.export(&id, 1).is_ok());
        assert!(g.remove(&path, &id, 1, false).is_err());
        g.rename(&path, &id, 1, "A".into()).unwrap();
        assert!(g.remove(&path, &id, 1, true).is_err());
        let g = Gallery::load(&path, "s").unwrap();
        assert!(g.export(&id, 2).is_ok());
        assert!(Gallery::load(&path, "x").is_err());
        assert!(!g.status(0).unwrap().to_string().contains("embedding"));
        fs::write(&path, "broken").unwrap();
        assert!(Gallery::load(&path, "s").is_err());
        assert_eq!(fs::read_to_string(&path).unwrap(), "broken");
        let invalid = format!("Ева\t1{}\n", ",0".repeat(511));
        fs::write(&path, &invalid).unwrap();
        assert_eq!(Gallery::load(&path, "s").err(), Some("storage"));
        assert_eq!(fs::read_to_string(&path).unwrap(), invalid);
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn full_gallery_rejects_new_voices_but_allows_replacement() {
        let dir = std::env::temp_dir().join(new_id().unwrap());
        fs::create_dir(&dir).unwrap();
        let path = dir.join("speakers.conf");
        let mut g = Gallery::load(&path, "s").unwrap();
        g.profiles = (0..MAX_PROFILES)
            .map(|i| Profile {
                id: format!("{i:032x}"),
                name: format!("Voice {i}"),
                revision: 1,
                origin: true,
                embedding: v(1.),
            })
            .collect();
        assert_eq!(g.validate_start("Eva", None), Err("storage"));
        assert_eq!(
            g.import(&path, "s", new_id().unwrap(), "Eva".into(), 1, v(1.)),
            Err("storage")
        );
        assert_eq!(
            g.validate_start("Voice 1", Some((&g.profiles[1].id, 1))),
            Ok(Some(1))
        );
        assert!(!path.exists());
        fs::remove_dir(dir).unwrap();
    }

    #[test]
    fn replacement_checks_revision_again_before_writing() {
        let dir = std::env::temp_dir().join(new_id().unwrap());
        fs::create_dir(&dir).unwrap();
        let path = dir.join("speakers.conf");
        let mut g = Gallery::load(&path, "s").unwrap();
        g.record_if(&path, "Eva", None, v(1.), || true).unwrap();
        let id = g.identify(&v(1.), 0.75).unwrap().id;
        let replace = Some((id.as_str(), 1));

        g.validate_start("Eva", replace).unwrap();
        g.record_if(&path, "Eva", replace, v(0.), || true).unwrap();
        let fresh = fs::read(&path).unwrap();
        let page = g.status(0).unwrap();
        assert_eq!(g.validate_start("Eva", replace), Err("stale"));
        assert_eq!(
            g.record_if(&path, "Eva", replace, v(1.), || true),
            Err("stale")
        );
        assert_eq!(fs::read(&path).unwrap(), fresh);
        assert_eq!(g.status(0).unwrap(), page);
        assert!(Gallery::load(&path, "s").unwrap().export(&id, 2).is_ok());
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn load_removes_only_interrupted_gallery_files() {
        let dir = std::env::temp_dir().join(new_id().unwrap());
        fs::create_dir(&dir).unwrap();
        let path = dir.join("speakers.conf");
        let mut g = Gallery::load(&path, "s").unwrap();
        g.record_if(&path, "Eva", None, v(1.), || true).unwrap();
        let saved = fs::read(&path).unwrap();
        let interrupted = path.with_extension("b".repeat(32));
        fs::write(&interrupted, &saved).unwrap();
        let malformed = path.with_extension("c".repeat(31));
        let unrelated = dir.join(format!("state.{}", "c".repeat(32)));
        fs::write(&malformed, "keep").unwrap();
        fs::write(&unrelated, "keep").unwrap();
        let link = path.with_extension("d".repeat(32));
        std::os::unix::fs::symlink(&path, &link).unwrap();
        let directory = path.with_extension("e".repeat(32));
        fs::create_dir(&directory).unwrap();

        let g = Gallery::load(&path, "s").unwrap();
        assert_eq!(g.identify(&v(1.), 0.75).unwrap().name, "Eva");
        assert_eq!(fs::read(&path).unwrap(), saved);
        assert!(!interrupted.exists());
        assert_eq!(fs::read(&malformed).unwrap(), b"keep");
        assert_eq!(fs::read(&unrelated).unwrap(), b"keep");
        assert!(fs::symlink_metadata(link).unwrap().is_symlink());
        assert!(directory.is_dir());

        fs::remove_file(&path).unwrap();
        fs::write(&interrupted, saved).unwrap();
        assert!(Gallery::load(&path, "s").unwrap().is_empty());
        assert!(!interrupted.exists());
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn empty_file_does_not_override_gallery_but_explicit_empty_json_does() {
        let dir = std::env::temp_dir().join(new_id().unwrap());
        fs::create_dir(&dir).unwrap();
        let path = dir.join("speakers.conf");
        let mut g = Gallery::load(&path, "s").unwrap();
        g.record_if(&path, "Eva", None, v(1.), || true).unwrap();
        let page = g.status(0).unwrap();
        let profile = &page["profiles"][0];
        g.remove(
            &path,
            profile["id"].as_str().unwrap(),
            profile["revision"].as_u64().unwrap(),
            true,
        )
        .unwrap();
        assert!(Gallery::load(&path, "s").unwrap().is_empty());

        for truncated in ["", " \r\n\t"] {
            fs::write(&path, truncated).unwrap();
            assert_eq!(Gallery::load(&path, "s").err(), Some("storage"));
            assert_eq!(fs::read_to_string(&path).unwrap(), truncated);
        }
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn status_generation_tracks_committed_pages_and_reloads() {
        let dir = std::env::temp_dir().join(new_id().unwrap());
        fs::create_dir(&dir).unwrap();
        let path = dir.join("speakers.conf");
        let mut g = Gallery::load(&path, "s").unwrap();
        for i in 0..33 {
            g.record_if(&path, &format!("Person {i}"), None, v(1.), || true)
                .unwrap();
        }
        let first = g.status(0).unwrap();
        let second = g.status(32).unwrap();
        assert_eq!(first["next_offset"], 32);
        assert_eq!(first["generation"], second["generation"]);
        assert_eq!(second["profiles"][0]["name"], "Person 32");

        let first_id = first["profiles"][0]["id"].as_str().unwrap();
        assert!(
            g.rename(&dir.join("missing/file"), first_id, 1, "Eva".into())
                .is_err()
        );
        assert_eq!(g.status(0).unwrap(), first);

        let file_before = fs::read(&path).unwrap();
        assert_eq!(
            g.record_if(&path, "Person 0", Some((first_id, 1)), v(0.), || false),
            Err("stale")
        );
        assert_eq!(g.status(0).unwrap(), first);
        assert_eq!(fs::read(&path).unwrap(), file_before);
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 1);

        g.rename(&path, first_id, 1, "Eva".into()).unwrap();
        let renamed = g.status(0).unwrap();
        assert_ne!(first["generation"], renamed["generation"]);
        g.remove(
            &path,
            first_id,
            renamed["profiles"][0]["revision"].as_u64().unwrap(),
            true,
        )
        .unwrap();
        let shifted = g.status(32).unwrap();
        assert_ne!(renamed["generation"], shifted["generation"]);
        assert_eq!(shifted["profiles"], json!([]));

        let reload = Gallery::load(&path, "s").unwrap();
        assert_ne!(
            reload.status(0).unwrap()["generation"],
            shifted["generation"]
        );
        fs::remove_dir_all(dir).unwrap();
    }
}
