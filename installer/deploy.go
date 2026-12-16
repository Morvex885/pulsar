package main

import (
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"time"
)

const (
	supervisorReloadPending = ".supervisor-reload"
	supervisorReloadApplied = ".supervisor-applied"
)

// build builds missing outputs in a repository checkout; the release archive ships them and no
// sources.
func build() bool {
	sat := filepath.Join(root, "satellite")
	if _, err := os.Stat(filepath.Join(sat, "Makefile")); err != nil {
		return true
	}
	fmt.Println(tr("build_start"))
	fail := func(err error) bool {
		fmt.Fprintln(os.Stderr, tr("build_failed", err))
		return false
	}
	mk := exec.Command("make", "-C", sat, fmt.Sprintf("-j%d", runtime.NumCPU()))
	mk.Stderr = os.Stderr
	if err := mk.Run(); err != nil {
		return fail(err)
	}
	if opts.ssh {
		for _, a := range []string{"aarch64", "armhf"} {
			if st, err := os.Stat(filepath.Join(root, "ssh", "out", a, "dropbearmulti")); err != nil || st.Size() == 0 {
				b := exec.Command(filepath.Join(root, "ssh", "build.sh"))
				b.Stderr = os.Stderr
				if err := b.Run(); err != nil {
					return fail(err)
				}
				break
			}
		}
	}
	return true
}

func sha256File(p string) string {
	f, err := os.Open(p)
	if err != nil {
		return ""
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return ""
	}
	return hex.EncodeToString(h.Sum(nil))
}

var metaIdentity = regexp.MustCompile(`^[0-9]+:[0-9]+$`)
var metaUpload = regexp.MustCompile(`^/data/pulsar/\.pulsar-meta\.[A-Za-z0-9]+$`)

func deployMeta(s, arch string) error {
	local := filepath.Join(root, "satellite", "build", arch, "pulsar-meta")
	fi, err := os.Stat(local)
	if err != nil || !fi.Mode().IsRegular() || fi.Size() == 0 {
		return &diagnostic{key: "meta_file_missing", args: []any{local}}
	}
	want := sha256File(local)
	if want == "" {
		return &diagnostic{key: "cannot_hash", args: []any{local}}
	}

	dst := dataDir + "/pulsar-meta"
	probe := func(path string) bool {
		out, err := sh(s, path+" identity "+dataDir+" 2>/dev/null")
		return err == nil && metaIdentity.MatchString(out)
	}
	if _, err := sh(s, "mkdir -p "+dataDir); err != nil {
		return err
	}
	have, err := sh(s, "[ ! -L "+dst+" ] && [ -f "+dst+" ] && sha256sum "+dst)
	if err == nil && firstField(have) == want && probe(dst) {
		return nil
	}
	// Старый ADB SEND может расширить права файла; каталог остаётся закрытым до mv.
	stage, err := sh(s, "umask 077; mktemp -d "+dataDir+"/.pulsar-meta.XXXXXX")
	if err != nil || !metaUpload.MatchString(stage) {
		return &diagnostic{key: "meta_stage_failed"}
	}
	tmp := stage + "/pulsar-meta"
	defer sh(s, "rm -f "+tmp+" && rmdir "+stage)
	if err := push(s, local, tmp); err != nil {
		return err
	}
	got, err := sh(s, "sha256sum "+tmp)
	if err != nil || firstField(got) != want {
		return &diagnostic{key: "meta_push_corrupted"}
	}
	if _, err := sh(s, "chmod 755 "+tmp); err != nil {
		return err
	}
	if !probe(tmp) {
		return &diagnostic{key: "meta_probe_failed", args: []any{arch}}
	}
	_, err = sh(s, "[ ! -d "+dst+" ] && mv -f "+tmp+" "+dst)
	return err
}

// installOne deploys, (re)starts and checks one station; every step checks its own status. note is
// set when autostart could not be (re)written; lost: the station has no autostart at all.
func installOne(st station) (ok bool, note string, lost bool) {
	s := st.serial
	bin := filepath.Join(root, "satellite", "build", st.arch, "pulsar")
	if fi, err := os.Stat(bin); err != nil || fi.Size() == 0 {
		fmt.Fprintln(os.Stderr, tr("daemon_missing", s, bin))
		return false, "", false
	}
	ts := time.Now().Format("20060102150405")
	changed, reload, ok := deployFiles(s, bin, st.arch, st.code, st.zigbee)
	if !ok {
		return false, "", false
	}
	fmt.Println(tr("autostart_start", s))
	note, lost, ok = bootAutostart(s, ts)
	if !ok {
		return false, "", false
	}
	if opts.noEnable {
		return true, note, lost
	}
	fmt.Println(tr("daemon_start", s))
	// Marker in the log: the health check looks only at what happens after it.
	mark := fmt.Sprintf("=== install-marker %d %d", os.Getpid(), time.Now().Unix())
	_ = shTo(os.Stdout, s, "echo '"+mark+"' >> /tmp/pulsar.log")
	startErr := startInstalled(s, reload != "")
	fmt.Println()
	if !healthCheck(s, changed, mark, time.Sleep) {
		return false, note, lost
	}
	if startErr == nil && reload != "" {
		if err := acknowledgeSupervisor(s, reload); err != nil {
			fmt.Fprintln(os.Stderr, tr("supervisor_ack_failed", s, err))
		}
	}
	_ = shTo(os.Stdout, s, dataDir+"/ctl.sh status; "+dataDir+"/ctl.sh log 5")
	fmt.Println()
	return true, note, lost
}

func startInstalled(s string, reload bool) error {
	const running = "{ pidof supervise.sh || pidof pulsar; } >/dev/null"
	action, prepare := "restart", ""
	if reload {
		action = "reload"
		// 75 после reload --stop подтверждает остановку, но не закрытие окна Bluetooth.
		prepare = "if " + running + "; then ./ctl.sh reload --stop || { rc=$?; [ \"$rc\" = 75 ] || exit \"$rc\"; }; fi; "
	}
	// 76 — запрос принят, но окончательный запуск проверит healthCheck.
	return shTo(os.Stdout, s, "cd "+dataDir+" && "+
		"if [ -f enabled ] && "+running+"; then ./ctl.sh "+action+"; else "+prepare+
		"./ctl.sh enable || [ \"$?\" = 76 ]; fi")
}

func writeSupervisorGeneration(file, generation string) string {
	return "printf '%s\\n' " + generation + " > " + file
}

func acknowledgeSupervisor(s, generation string) error {
	// Не удаляем запрос: параллельная установка могла записать уже другое поколение.
	return shTo(os.Stdout, s, "cd "+dataDir+" && "+writeSupervisorGeneration(supervisorReloadApplied, generation))
}

// deployFiles переносит файлы на станцию; непустой reload требует подтвердить
// загрузку этого поколения супервизора после проверки здоровья демона.
func deployFiles(s, bin, arch, code string, zigbee bool) (changed bool, reload string, ok bool) {
	changed = true
	sshOut := filepath.Join(root, "ssh", "out", arch)
	deploy := filepath.Join(root, "satellite", "deploy")
	scripts := filepath.Join(deploy, "station")
	fmt.Println(tr("deploy_daemon", s, arch))
	if err := deployMeta(s, arch); err != nil {
		fmt.Fprintln(os.Stderr, tr("meta_install_failed", s, err))
		return
	}
	want := sha256File(bin)
	have, _ := sh(s, "[ -f "+dataDir+"/pulsar ] && sha256sum "+dataDir+"/pulsar")
	if want == firstField(have) {
		fmt.Println(tr("daemon_identical"))
		changed = false
	} else {
		if push(s, bin, dataDir+"/pulsar.new") != nil {
			return
		}
		got, _ := sh(s, "sha256sum "+dataDir+"/pulsar.new")
		if want != firstField(got) {
			_ = shTo(os.Stdout, s, "rm -f "+dataDir+"/pulsar.new")
			fmt.Fprintln(os.Stderr, tr("daemon_push_corrupted", s))
			return
		}
	}
	// Scripts: a running shell reads its script incrementally, so replace them atomically (new inode).
	// После прерванной установки хеш на диске уже может совпадать, а процесс работает со старым inode.
	supHave, _ := sh(s, "cd "+dataDir+" && "+
		"{ [ ! -e "+supervisorReloadPending+" ] || { pending=$(cat "+supervisorReloadPending+") && "+
		"applied=$(cat "+supervisorReloadApplied+" 2>/dev/null) && [ -n \"$pending\" ] && [ \"$pending\" = \"$applied\" ]; }; } && "+
		"sha256sum supervise.sh")
	for _, f := range []string{"boot.sh", "supervise.sh", "ctl.sh"} {
		if push(s, filepath.Join(scripts, f), dataDir+"/"+f+".new") != nil {
			return
		}
	}
	publish := ""
	if firstField(supHave) != sha256File(filepath.Join(scripts, "supervise.sh")) {
		reload = rand.Text()
		publish = writeSupervisorGeneration(supervisorReloadPending, reload) + " && "
	}
	// После сбоя питания потребитель не должен остаться с предыдущей версией зависимости.
	if shTo(os.Stdout, s, "cd "+dataDir+" && chmod 755 boot.sh.new supervise.sh.new ctl.sh.new &&\n"+
		"     "+publish+"sync && mv supervise.sh.new supervise.sh && sync &&\n"+
		"     mv ctl.sh.new ctl.sh && sync && mv boot.sh.new boot.sh") != nil {
		return
	}
	if code == "yandexmini" {
		// The Mini needs a dmix PCM over hw:0,0 so MUSIC, ANNOUNCE and Sendspin share the
		// speaker; the daemon selects /data/pulsar/asound.conf through ALSA_CONFIG_PATH.
		want := sha256File(filepath.Join(deploy, "asound.conf"))
		have, _ := sh(s, "[ -f "+dataDir+"/asound.conf ] && sha256sum "+dataDir+"/asound.conf")
		if want == "" || firstField(have) != want {
			if push(s, filepath.Join(deploy, "asound.conf"), dataDir+"/asound.conf.new") != nil {
				return
			}
			got, _ := sh(s, "sha256sum "+dataDir+"/asound.conf.new")
			if want == "" || want != firstField(got) {
				_ = shTo(os.Stdout, s, "rm -f "+dataDir+"/asound.conf.new")
				fmt.Fprintln(os.Stderr, tr("file_push_corrupted", s, "asound.conf"))
				return
			}
			if reload == "" {
				reload = rand.Text()
			}
			if shTo(os.Stdout, s, "cd "+dataDir+" && chmod 644 asound.conf.new && "+
				writeSupervisorGeneration(supervisorReloadPending, reload)+" && sync && mv asound.conf.new asound.conf && sync") != nil {
				return
			}
		}
	}
	if changed {
		if shTo(os.Stdout, s, "cd "+dataDir+" && chmod 755 pulsar.new &&\n"+
			"       { [ ! -f pulsar ] || cp -p pulsar pulsar.prev; } &&\n"+
			"       mv pulsar.new pulsar && sync") != nil {
			return
		}
	} else {
		_ = shTo(os.Stdout, s, "sync")
	}

	if zigbee && (!deployRadioImage(s, "zigbee-coordinator.ybl") || !deployRadioImage(s, "zigbee-router.ybl")) {
		return
	}

	if opts.ssh {
		fmt.Println(tr("deploy_dropbear", s))
		if shTo(os.Stdout, s, "mkdir -p /data/dropbear") != nil ||
			push(s, filepath.Join(sshOut, "dropbearmulti"), "/data/dropbear/dropbearmulti.new") != nil ||
			push(s, filepath.Join(sshOut, "sftp-server"), "/data/dropbear/sftp-server.new") != nil ||
			push(s, filepath.Join(root, "ssh", "start.sh"), "/data/dropbear/start.sh") != nil {
			return
		}
		// Running binaries stay busy; mv replaces them atomically.
		if shTo(os.Stdout, s, "cd /data/dropbear && chmod 755 dropbearmulti.new sftp-server.new start.sh &&\n"+
			"       mv dropbearmulti.new dropbearmulti && mv sftp-server.new sftp-server && sync") != nil {
			return
		}
	}

	if opts.ssh {
		_ = shTo(os.Stdout, s, "pidof dropbear >/dev/null || /data/dropbear/start.sh </dev/null >/dev/null 2>&1 &")
	}
	return changed, reload, true
}

// deployRadioImage copies one of pulsar's radio firmware images, read by the daemon only when the
// Zigbee role that needs it is chosen. A checkout without radio/build.sh output keeps the installed
// one.
func deployRadioImage(s, name string) bool {
	img := filepath.Join(root, "radio", "out", name)
	if fi, err := os.Stat(img); err != nil || fi.Size() == 0 {
		fmt.Println(tr("radio_image_missing", "radio/out/"+name))
		return true
	}
	want := sha256File(img)
	have, _ := sh(s, "[ -f "+dataDir+"/"+name+" ] && sha256sum "+dataDir+"/"+name)
	if firstField(have) == want {
		return true
	}
	if push(s, img, dataDir+"/"+name+".new") != nil {
		return false
	}
	got, _ := sh(s, "sha256sum "+dataDir+"/"+name+".new")
	if firstField(got) != want {
		_ = shTo(os.Stdout, s, "rm -f "+dataDir+"/"+name+".new")
		fmt.Fprintln(os.Stderr, tr("file_push_corrupted", s, name))
		return false
	}
	return shTo(os.Stdout, s, "cd "+dataDir+" && mv "+name+".new "+name+" && sync") == nil
}

// bootAutostart makes initPath current, then removes the hooks older installers added to
// rootkeeper.sh. note: autostart could not be written (said in the final summary); lost: nothing
// starts pulsar at boot; !ok: station error.
func bootAutostart(s, ts string) (note string, lost, ok bool) {
	// Dropbear is installed by --ssh, in this run or an earlier one: never drop its autostart.
	_, err := sh(s, "[ -x /data/dropbear/start.sh ]")
	want := initScript(err == nil)
	sum := sha256.Sum256([]byte(want))
	wantSum := hex.EncodeToString(sum[:])
	if have, _ := sh(s, "[ -f "+initPath+" ] && sha256sum "+initPath); firstField(have) == wantSum {
		fmt.Println(tr("init_up_to_date", initPath))
	} else {
		reason, ok := writeInitScript(s, want, wantSum)
		if !ok {
			return "", false, false
		}
		if reason != nil {
			explanation := reason.Error()
			fmt.Println(tr("init_not_written", initPath, explanation))
			note, lost := autostartFallback(s, explanation)
			return note, lost, true
		}
	}
	return "", false, migrateRootkeeper(s, ts)
}

// writeInitScript записывает want в initPath. reason != nil — отказ без записи
// (корневая ФС защищена, не читается или не перемонтируется); !ok — ошибка станции уже выведена.
func writeInitScript(s, want, wantSum string) (reason *diagnostic, ok bool) {
	mounts, err := sh(s, "cat /proc/mounts")
	if err != nil {
		return &diagnostic{key: "rootfs_unreadable", args: []any{"/proc/mounts"}}, true
	}
	rw, found := rootMountRW(mounts)
	if !found {
		return &diagnostic{key: "rootfs_missing_mount"}, true
	}
	cmdline, err := sh(s, "cat /proc/cmdline")
	if err != nil {
		return &diagnostic{key: "rootfs_unreadable", args: []any{"/proc/cmdline"}}, true
	}
	// The pipe keeps ls from formatting for the pty (columns, colour).
	mapper, _ := sh(s, "ls /dev/mapper 2>/dev/null | cat")
	df, err := sh(s, "df /etc /system/vendor/quasar")
	if err != nil {
		return &diagnostic{key: "command_failed", args: []any{"df /etc /system/vendor/quasar"}}, true
	}
	if r := rootfsGuard(cmdline, mapper, df); r != nil {
		return r, true
	}
	fmt.Println(tr("rootfs_writable"))

	tmp, err := os.MkdirTemp("", "pulsar-install")
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		return nil, false
	}
	defer os.RemoveAll(tmp)
	file := filepath.Join(tmp, "S99zpulsar")
	if err := os.WriteFile(file, []byte(want), 0o644); err != nil {
		fmt.Fprintln(os.Stderr, err)
		return nil, false
	}
	src := dataDir + "/S99zpulsar.new"
	if push(s, file, src) != nil {
		return nil, false
	}
	defer sh(s, "rm -f "+src)
	// Checked by the shell that runs it at boot (busybox sh).
	if _, err := sh(s, "sh -n "+src); err != nil {
		fmt.Fprintln(os.Stderr, tr("init_syntax_failed", s, src))
		return nil, false
	}
	if !rw {
		// Whatever happened in between, / must not stay read-write.
		defer func() {
			m, err := sh(s, "cat /proc/mounts")
			if now, _ := rootMountRW(m); err == nil && !now {
				return
			}
			_, _ = sh(s, "mount -o remount,ro /")
			m, err = sh(s, "cat /proc/mounts")
			if now, _ := rootMountRW(m); err == nil && !now {
				return
			}
			fmt.Fprintln(os.Stderr, tr("rootfs_still_writable", s, "mount -o remount,ro /"))
			ok = false
		}()
	}
	out, err := shRaw(s, writeInitCmd(src, wantSum, !rw))
	if strings.Contains(out, "remount-rw-failed") {
		return &diagnostic{key: "command_failed", args: []any{"mount -o remount,rw /"}}, true
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, tr("init_write_failed", s, initPath, out))
		return nil, false
	}
	if got, _ := sh(s, "sha256sum "+initPath); firstField(got) != wantSum {
		fmt.Fprintln(os.Stderr, tr("file_differs", s, initPath))
		return nil, false
	}
	fmt.Println(tr("init_written", initPath))
	for _, l := range splitLines(want) {
		fmt.Println("  " + l)
	}
	return nil, true
}

// writeInitCmd is one device command, so the read-write window never spans two adb calls. The
// ignored HUP lets it finish if adb drops; the dot name keeps rcS's S??* glob from running a
// partial file. The subshell keeps exit from skipping shRaw's status echo.
func writeInitCmd(src, sum string, remount bool) string {
	l := []string{"( trap '' HUP INT"}
	if remount {
		l = append(l, "mount -o remount,rw / || { echo remount-rw-failed; exit 1; }")
	}
	l = append(l,
		"T=/etc/init.d/.S99zpulsar.tmp",
		"cp "+src+" $T && chmod 755 $T && set -- $(sha256sum $T) && [ \"$1\" = "+sum+" ] && mv $T "+initPath+" && sync",
		"rc=$?",
		"rm -f $T")
	if remount {
		l = append(l, "mount -o remount,ro / || rc=1")
	}
	l = append(l, "exit $rc )")
	return strings.Join(l, "\n")
}

// autostartFallback tells, after initPath could not be written, what still starts pulsar at boot.
func autostartFallback(s, reason string) (note string, lost bool) {
	if _, err := sh(s, "grep -qxF '"+hookSat+"' "+initPath); err == nil {
		return tr("autostart_keep_init", initPath, reason), false
	}
	if rk, exists, ok := readRootkeeper(s); ok && exists && hookActive(rk) {
		if _, err := sh(s, "grep -q rootkeeper.sh /system/vendor/quasar/onboot.sh"); err == nil {
			return tr("autostart_keep_hook", initPath, reason, rkPath), false
		}
	}
	return tr("autostart_missing", reason, dataDir+"/ctl.sh enable"), true
}

// readRootkeeper returns rkPath's content; exists is false when there is no such file.
func readRootkeeper(s string) (rk string, exists, ok bool) {
	if _, err := sh(s, "[ -f "+rkPath+" ]"); err != nil {
		return "", false, true
	}
	tmp, err := os.MkdirTemp("", "pulsar-install")
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		return "", true, false
	}
	defer os.RemoveAll(tmp)
	f := filepath.Join(tmp, "rk")
	if pull(s, rkPath, f) != nil {
		return "", true, false
	}
	b, err := os.ReadFile(f)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		return "", true, false
	}
	return string(b), true, true
}

// migrateRootkeeper removes the hook lines older installers added to rootkeeper.sh (now in
// initPath), keeping a backup. Never creates or deletes the file: it belongs to the root method.
func migrateRootkeeper(s, ts string) bool {
	rk, exists, ok := readRootkeeper(s)
	if !ok || !exists {
		return ok
	}
	out, removed := unhookRootkeeper(rk)
	if removed == 0 {
		return true
	}
	// Nothing but our hook lines and the blank separators we added may go.
	if bad := checkRootkeeper(out, rk); bad != "" {
		fmt.Fprintln(os.Stderr, tr("rootkeeper_unhook_unsafe", s, rkPath, bad))
		return false
	}
	tmp, err := os.MkdirTemp("", "pulsar-install")
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		return false
	}
	defer os.RemoveAll(tmp)
	newFile := filepath.Join(tmp, "rk.new")
	if err := os.WriteFile(newFile, []byte(out), 0o644); err != nil {
		fmt.Fprintln(os.Stderr, err)
		return false
	}
	if push(s, newFile, rkPath+".new") != nil {
		return false
	}
	if _, err := sh(s, "sh -n "+rkPath+".new"); err != nil {
		_, _ = sh(s, "rm -f "+rkPath+".new")
		fmt.Fprintln(os.Stderr, tr("rootkeeper_syntax_failed", s, rkPath+".new"))
		return false
	}
	bak := rkPath + ".bak-" + ts
	if shTo(os.Stdout, s, "cp -p "+rkPath+" "+bak+" && chmod 755 "+rkPath+".new && mv "+rkPath+".new "+rkPath+" && sync") != nil {
		return false
	}
	if got, _ := sh(s, "sha256sum "+rkPath); firstField(got) != sha256File(newFile) {
		fmt.Fprintln(os.Stderr, tr("file_differs", s, rkPath))
		return false
	}
	fmt.Println(tr("rootkeeper_unhooked", rkPath, bak))
	d, _ := shRaw(s, "diff "+bak+" "+rkPath)
	for _, l := range splitLines(d) {
		fmt.Println("  " + l)
	}
	return true
}

// healthCheck подтверждает один и тот же запуск двумя наблюдениями.
// Отсутствие запуска — не доказательство сбоя нового бинаря.
func healthCheck(s string, changed bool, mark string, wait func(time.Duration)) bool {
	var log string
	var unknown *diagnostic
	bad, seenHealthy := false, false
	for round, delay := range [...]time.Duration{10 * time.Second, 20 * time.Second, 20 * time.Second} {
		wait(delay)
		// The log may have been copy-truncated by supervise.sh meanwhile: the older half is in .1.
		full, _ := sh(s, "cat /tmp/pulsar.log.1 /tmp/pulsar.log 2>/dev/null | tail -n 1500")
		log, _ = sh(s, "tail -n 600 /tmp/pulsar.log")
		if !strings.Contains(log, mark) {
			if strings.Contains(full, mark) {
				log = full
			} else {
				log = ""
			}
		}
		if log == "" {
			unknown = &diagnostic{key: "health_marker_missing"}
			break
		}
		// The old daemon's exit (and the restart) land after the marker: judge only what follows
		// the first `=== start` after it, which is the new daemon's.
		_, log, _ = strings.Cut(log, mark)
		i := strings.Index(log, "=== start")
		if i < 0 {
			if round == 0 {
				continue
			}
			unknown = &diagnostic{key: "health_start_pending", args: []any{log}}
			break
		}
		log = log[i:]
		n := 0
		for _, l := range strings.Split(log, "\n") {
			if strings.HasPrefix(l, "=== start") {
				n++
			}
		}
		// «=== alsa:» от supervise.sh — не сбой; см. docs/development.md, «Супервизор».
		if shTo(os.Stdout, s, "pidof pulsar >/dev/null") != nil || n != 1 ||
			strings.Contains(log, "=== CRASH") || strings.Contains(log, "=== exit") || strings.Contains(log, "=== supervise") {
			bad = true
			break
		}
		if seenHealthy {
			break
		}
		seenHealthy = true
	}
	if unknown != nil {
		fmt.Fprintln(os.Stderr, tr("health_unknown", s, unknown))
		return false
	}
	if !bad {
		fmt.Println(tr("health_ok", s))
		return true
	}
	fmt.Fprintln(os.Stderr, tr("health_failed", s))
	lines := strings.Split(log, "\n")
	if len(lines) > 15 {
		lines = lines[len(lines)-15:]
	}
	fmt.Fprintln(os.Stderr, strings.Join(lines, "\n"))
	if changed && shTo(os.Stdout, s, "[ -f "+dataDir+"/pulsar.prev ]") == nil && (opts.yes || confirmRollback()) {
		if err := shTo(os.Stdout, s, dataDir+"/ctl.sh rollback"); err != nil {
			fmt.Fprintln(os.Stderr, tr("rollback_failed", s, err))
		} else {
			fmt.Fprintln(os.Stderr, tr("rollback_done", s, dataDir+"/pulsar.bad"))
		}
	}
	return false
}

func confirmRollback() bool {
	for {
		answer, err := readLine(tr("rollback_prompt"))
		if err != nil {
			if !errors.Is(err, io.EOF) {
				fmt.Fprintln(os.Stderr, tr("input_error", err))
			}
			return false
		}
		switch strings.ToLower(answer) {
		case "", "y", "yes", "д", "да":
			return true
		case "n", "no", "н", "нет":
			return false
		}
		fmt.Fprintln(os.Stderr, tr("rollback_retry"))
	}
}
