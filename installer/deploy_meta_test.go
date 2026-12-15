package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func TestDeployMeta(t *testing.T) {
	if runtime.GOOS != "linux" {
		t.Skip("requires Linux shell and coreutils")
	}
	hostMV, err := exec.LookPath("mv")
	if err != nil {
		t.Fatal(err)
	}
	oldRoot, oldADB, oldOpts, oldLang := root, adbPath, opts, installerLanguage
	t.Cleanup(func() { root, adbPath, opts, installerLanguage = oldRoot, oldADB, oldOpts, oldLang })
	const working = "#!/bin/sh\n[ \"$1\" = identity ] && [ -d \"$2\" ] && echo 12:345\n"
	const nonzero = "#!/bin/sh\necho 12:345; exit 1\n"
	const controller = `#!/bin/sh
printf '%s\n' "$*" >> "$META_FIXTURE/actions"
if [ "$*" = "reload --stop" ]; then exit "${META_STOP_STATUS:-0}"; fi
if [ "$1" = enable ]; then exit "${META_ENABLE_STATUS:-0}"; fi
[ "${META_CTL_FAIL:-0}" = 0 ]
`
	for _, tc := range []struct {
		name, local, existing, fault string
		mode                         os.FileMode
		ok, upload                   bool
	}{
		{"identical", working, working, "", 0o755, true, false},
		{"repair", working, working, "", 0o644, true, true},
		{"publish", working, "old helper", "", 0o755, true, true},
		{"corrupted", working, "old helper", "corrupt", 0o755, false, true},
		{"nonzero", nonzero, "old helper", "", 0o755, false, true},
		{"identical-nonzero", nonzero, nonzero, "", 0o755, false, true},
		{"bad-output", "#!/bin/sh\necho not-an-inode\n", "old helper", "", 0o755, false, true},
		{"missing-ru", "", "old helper", "", 0o755, false, false},
		{"missing-en", "", "old helper", "", 0o755, false, false},
		{"interrupted-supervisor", working, "old helper", "supervise.sh.new", 0o755, false, true},
		{"interrupted-after-supervisor", working, "old helper", "after-supervisor", 0o755, false, true},
		{"interrupted-supervisor-sync", working, "old helper", "sync-supervisor", 0o755, false, true},
		{"interrupted-controller-sync", working, "old helper", "sync-controller", 0o755, false, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			tmp := filepath.Join(t.TempDir(), "fixture with spaces")
			root = filepath.Join(tmp, "checkout")
			adbPath = filepath.Join(tmp, "adb")
			device := filepath.Join(tmp, "device")
			trace := filepath.Join(tmp, "trace")
			build := filepath.Join(root, "satellite", "build", "armhf")
			write := func(p, text string, mode os.FileMode) {
				t.Helper()
				if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
					t.Fatal(err)
				}
				if err := os.WriteFile(p, []byte(text), mode); err != nil {
					t.Fatal(err)
				}
			}
			contents := func(p string) string {
				t.Helper()
				b, err := os.ReadFile(p)
				if err != nil {
					t.Fatal(err)
				}
				return string(b)
			}
			t.Setenv("META_FIXTURE", tmp)
			t.Setenv("META_TRACE", trace)
			t.Setenv("META_FAULT", tc.fault)
			t.Setenv("META_HOST_MV", hostMV)
			write(trace, "", 0o600)
			write(filepath.Join(tmp, "bin", "sync"), `#!/bin/sh
case "$META_FAULT" in
  sync-supervisor) [ "$(cat "$META_FIXTURE/device/supervise.sh")" = "old supervise.sh" ] ;;
  sync-controller) [ "$(cat "$META_FIXTURE/device/ctl.sh")" = "old ctl.sh" ] ;;
esac
`, 0o755)
			write(filepath.Join(tmp, "bin", "mv"), `#!/bin/sh
if [ "$META_FAULT" = "$1" ]; then exit 1; fi
if [ "$META_FAULT:$1" = after-supervisor:supervise.sh.new ]; then
  "$META_HOST_MV" "$@"
  exit 1
fi
exec "$META_HOST_MV" "$@"
`, 0o755)
			write(adbPath, `#!/bin/sh
set -eu
[ "$1:$2" = -s:fixture ]
cd "$META_FIXTURE"
export PATH="$META_FIXTURE/bin:$PATH"
case "$3" in
  push)
    printf 'push %s\n' "$5" >> "$META_TRACE"
    case "$5" in /data/pulsar/*) ;; *) exit 2 ;; esac
    dest=./device/${5#/data/pulsar/}
    if [ "$META_FAULT" = corrupt ]; then printf corrupt > "$dest"; else cp "$4" "$dest"; fi
    case "$dest" in ./device/.pulsar-meta.*)
      chmod 666 "$dest"
      [ "$(stat -c '%a' "${dest%/*}")" = 700 ] || exit 2 ;;
    esac ;;
  shell)
    printf '%s\n' "$4" >> "$META_TRACE"
    case "$4" in *"/tmp/pulsar.log"*|*"/etc/"*|*"/system/"*) exit 2 ;; esac
    script=$(printf '%s\n' "$4" | sed 's|/data/pulsar|./device|g')
    sh -c "$script" | sed 's|\./device/\.pulsar-meta\.|/data/pulsar/.pulsar-meta.|g' ;;
  *) exit 2 ;;
esac
`, 0o755)
			if tc.local != "" {
				write(filepath.Join(build, "pulsar-meta"), tc.local, 0o755)
			}
			bin := filepath.Join(build, "pulsar")
			write(bin, "new binary", 0o755)
			protected := []string{"pulsar", "pulsar.prev", "enabled", "boot.sh", "supervise.sh", "ctl.sh"}
			for _, f := range protected {
				write(filepath.Join(device, f), "old "+f, 0o755)
			}
			for _, f := range []string{"boot.sh", "supervise.sh"} {
				write(filepath.Join(root, "satellite", "deploy", "station", f), "new "+f, 0o755)
			}
			write(filepath.Join(root, "satellite", "deploy", "station", "ctl.sh"), controller, 0o755)
			remote := filepath.Join(device, "pulsar-meta")
			write(remote, tc.existing, tc.mode)
			var ok bool
			var stderr *os.File
			if strings.HasPrefix(tc.name, "missing-") {
				installerLanguage = strings.TrimPrefix(tc.name, "missing-")
				var err error
				stderr, err = os.Create(filepath.Join(tmp, "stderr"))
				if err != nil {
					t.Fatal(err)
				}
				oldStderr := os.Stderr
				os.Stderr = stderr
				t.Cleanup(func() {
					os.Stderr = oldStderr
					installerLanguage = oldLang
					stderr.Close()
				})
			}
			if tc.ok {
				_, _, ok = deployFiles("fixture", bin, "armhf", "", false)
			} else {
				ok, _, _ = installOne(station{serial: "fixture", arch: "armhf"})
			}
			if stderr != nil {
				want := "не удалось установить pulsar-meta: "
				if installerLanguage == "en" {
					want = "cannot install pulsar-meta: "
				}
				output := contents(stderr.Name())
				if !strings.Contains(output, want+filepath.Join(build, "pulsar-meta")) {
					t.Fatalf("missing localized error with the helper path: %q", output)
				}
			}
			commands := contents(trace)
			if ok != tc.ok || strings.Contains(commands, "push /data/pulsar/.pulsar-meta.") != tc.upload {
				t.Fatalf("ok=%v; adb trace:\n%s", ok, commands)
			}
			if staged, err := filepath.Glob(filepath.Join(device, ".pulsar-meta.*")); err != nil || len(staged) != 0 {
				t.Fatalf("staging files left behind: %v (%v)", staged, err)
			}
			if tc.fault == "supervise.sh.new" || tc.fault == "after-supervisor" || strings.HasPrefix(tc.fault, "sync-") {
				wantSupervisor, wantCtl := "new supervise.sh", "old ctl.sh"
				if tc.fault == "supervise.sh.new" {
					wantSupervisor = "old supervise.sh"
				}
				if tc.fault == "sync-controller" {
					wantCtl = controller
				}
				if contents(remote) != working || contents(filepath.Join(device, "ctl.sh")) != wantCtl ||
					contents(filepath.Join(device, "boot.sh")) != "old boot.sh" ||
					contents(filepath.Join(device, "supervise.sh")) != wantSupervisor ||
					contents(filepath.Join(device, "pulsar")) != "old pulsar" {
					t.Fatalf("interrupted publication left incompatible scripts: %s", commands)
				}
				if tc.fault == "after-supervisor" {
					t.Setenv("META_FAULT", "")
					_, reload, ok := deployFiles("fixture", bin, "armhf", "", false)
					if !ok || reload == "" {
						t.Fatal("resuming the interrupted install did not schedule reload")
					}
					write(filepath.Join(tmp, "bin", "pidof"), "#!/bin/sh\n[ \"$1\" = supervise.sh ]\n", 0o755)
					t.Setenv("META_CTL_FAIL", "1")
					if err := startInstalled("fixture", true); err == nil {
						t.Fatal("failed reload reported success")
					}
					t.Setenv("META_CTL_FAIL", "0")
					if err := startInstalled("fixture", true); err != nil {
						t.Fatal(err)
					}
					if _, err := os.Stat(filepath.Join(device, supervisorReloadApplied)); !os.IsNotExist(err) {
						t.Fatalf("unverified start acknowledged reload: %v", err)
					}
					if err := os.Remove(filepath.Join(device, "enabled")); err != nil {
						t.Fatal(err)
					}
					t.Setenv("META_STOP_STATUS", "1")
					if err := startInstalled("fixture", true); err == nil {
						t.Fatal("enabled service after an unconfirmed stop")
					}
					t.Setenv("META_STOP_STATUS", "75")
					t.Setenv("META_ENABLE_STATUS", "76")
					if err := startInstalled("fixture", true); err != nil {
						t.Fatalf("confirmed stop with Bluetooth warning did not permit enable: %v", err)
					}
					// Подтверждение первого запуска не должно скрыть запрос от второй установки.
					_, newer, ok := deployFiles("fixture", bin, "armhf", "", false)
					if !ok || newer == "" || newer == reload {
						t.Fatal("unacknowledged supervisor change was not carried over")
					}
					if err := acknowledgeSupervisor("fixture", reload); err != nil {
						t.Fatal(err)
					}
					_, newer, ok = deployFiles("fixture", bin, "armhf", "", false)
					if !ok || newer == "" {
						t.Fatal("acknowledging the earlier supervisor lost a later reload request")
					}
					if err := acknowledgeSupervisor("fixture", newer); err != nil {
						t.Fatal(err)
					}
					_, unchanged, ok := deployFiles("fixture", bin, "armhf", "", false)
					if !ok || unchanged != "" {
						t.Fatal("acknowledged supervisor was scheduled for another reload")
					}
					if got := contents(filepath.Join(tmp, "actions")); got != "reload\nreload\nreload --stop\nreload --stop\nenable\n" {
						t.Fatalf("interrupted install used the wrong start action: %q", got)
					}
				}
				return
			}
			if !tc.ok {
				if contents(remote) != tc.existing || strings.Contains(commands, "push /data/pulsar/pulsar.new") ||
					strings.Contains(commands, ".sh.new") || strings.Contains(commands, "/etc/") ||
					strings.Contains(commands, "/tmp/pulsar.log") || strings.Contains(commands, "/ctl.sh ") {
					t.Fatalf("failed helper deployment touched the install: %s", commands)
				}
				for _, f := range protected {
					if contents(filepath.Join(device, f)) != "old "+f {
						t.Fatalf("%s changed despite helper failure", f)
					}
				}
				return
			}
			if contents(remote) != working || contents(filepath.Join(device, "pulsar")) != "new binary" {
				t.Fatal("helper or daemon not installed")
			}
			if tc.upload {
				publish := strings.Index(commands, "mv -f /data/pulsar/.pulsar-meta.")
				daemon := strings.Index(commands, "push /data/pulsar/pulsar.new")
				scripts := strings.Index(commands, "push /data/pulsar/boot.sh.new")
				if publish < 0 || daemon <= publish || scripts <= publish {
					t.Fatalf("helper was not published first: %s", commands)
				}
			}
		})
	}
}

func TestFindRootRejectsOldPayload(t *testing.T) {
	root := t.TempDir()
	t.Chdir(root)
	deploy := filepath.Join(root, "satellite", "deploy")
	if err := os.MkdirAll(filepath.Join(deploy, "station"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(deploy, "boot.sh"), []byte("#!/bin/sh\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	if dir, err := findRoot(); err == nil && dir == root {
		t.Fatalf("found obsolete payload at %s", dir)
	}
	if err := os.WriteFile(filepath.Join(deploy, "station", "boot.sh"), []byte("#!/bin/sh\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	if dir, err := findRoot(); err != nil || dir != root {
		t.Fatalf("findRoot() = %q, %v; want %q", dir, err, root)
	}
}
