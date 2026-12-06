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
	oldRoot, oldADB, oldOpts := root, adbPath, opts
	t.Cleanup(func() { root, adbPath, opts = oldRoot, oldADB, oldOpts })
	const working = "#!/bin/sh\n[ \"$1\" = identity ] && [ -d \"$2\" ] && echo 12:345\n"
	const nonzero = "#!/bin/sh\necho 12:345; exit 1\n"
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
		{"missing", "", "old helper", "", 0o755, false, false},
		{"interrupted-supervisor", working, "old helper", "supervise.sh.new", 0o755, false, true},
		{"interrupted-controller", working, "old helper", "ctl.sh.new", 0o755, false, true},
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
			write(filepath.Join(tmp, "bin", "sync"), "#!/bin/sh\nexit 0\n", 0o755)
			write(filepath.Join(tmp, "bin", "mv"), `#!/bin/sh
if [ "$META_FAULT" = "$1" ]; then exit 1; fi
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
			for _, f := range []string{"boot.sh", "supervise.sh", "ctl.sh"} {
				write(filepath.Join(root, "satellite", "deploy", "station", f), "new "+f, 0o755)
			}
			remote := filepath.Join(device, "pulsar-meta")
			write(remote, tc.existing, tc.mode)
			var ok bool
			if tc.ok {
				_, _, ok = deployFiles("fixture", bin, "armhf", "", false)
			} else {
				ok, _, _ = installOne(station{serial: "fixture", arch: "armhf"})
			}
			commands := contents(trace)
			if ok != tc.ok || strings.Contains(commands, "push /data/pulsar/.pulsar-meta.") != tc.upload {
				t.Fatalf("ok=%v; adb trace:\n%s", ok, commands)
			}
			if staged, err := filepath.Glob(filepath.Join(device, ".pulsar-meta.*")); err != nil || len(staged) != 0 {
				t.Fatalf("staging files left behind: %v (%v)", staged, err)
			}
			if strings.HasSuffix(tc.fault, ".sh.new") {
				wantSupervisor := "old supervise.sh"
				if tc.fault == "ctl.sh.new" {
					wantSupervisor = "new supervise.sh"
				}
				if contents(remote) != working || contents(filepath.Join(device, "ctl.sh")) != "old ctl.sh" ||
					contents(filepath.Join(device, "boot.sh")) != "old boot.sh" ||
					contents(filepath.Join(device, "supervise.sh")) != wantSupervisor ||
					contents(filepath.Join(device, "pulsar")) != "old pulsar" {
					t.Fatalf("interrupted publication left incompatible scripts: %s", commands)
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
