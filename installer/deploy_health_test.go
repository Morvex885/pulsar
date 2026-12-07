package main

import (
	"os"
	"path/filepath"
	"runtime"
	"testing"
	"time"
)

func TestHealthCheckDeferredStart(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("requires an executable shell script")
	}
	oldADB, oldOpts := adbPath, opts
	t.Cleanup(func() { adbPath, opts = oldADB, oldOpts })
	opts = options{yes: true}

	const mark = "=== install-marker fixture"
	const pending = "\n=== supervise: Bluetooth metadata unavailable\n"
	const started = pending + "=== start fixture\n"
	for _, tc := range []struct {
		name      string
		logs      []string
		healthy   bool
		rollbacks string
	}{
		{"still-waiting", []string{pending, pending}, false, ""},
		{"late-start", []string{pending, started, started}, true, ""},
		{"crash-after-wait", []string{pending, started + "=== CRASH\n"}, false, "rollback\n"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			tmp := t.TempDir()
			t.Setenv("HEALTH_FIXTURE", tmp)
			write := func(name, text string, mode os.FileMode) {
				t.Helper()
				if err := os.WriteFile(filepath.Join(tmp, name), []byte(text), mode); err != nil {
					t.Fatal(err)
				}
			}
			adbPath = filepath.Join(tmp, "adb")
			write("rollbacks", "", 0o600)
			write("adb", `#!/bin/sh
set -eu
[ "$1:$2:$3" = -s:fixture:shell ]
case "$4" in
  *'tail -n 1500'*|*'tail -n 600'*) cat "$HEALTH_FIXTURE/log" ;;
  'pidof pulsar >/dev/null'*|'[ -f /data/pulsar/pulsar.prev ]'*) ;;
  '/data/pulsar/ctl.sh rollback'*) printf 'rollback\n' >> "$HEALTH_FIXTURE/rollbacks" ;;
  *) exit 2 ;;
esac
printf '__rc=0\n'
`, 0o755)
			poll := 0
			healthy := healthCheck("fixture", true, mark, func(time.Duration) {
				if poll == len(tc.logs) {
					t.Fatal("health check exceeded the observation window")
				}
				write("log", mark+tc.logs[poll], 0o600)
				poll++
			})
			rollbacks, err := os.ReadFile(filepath.Join(tmp, "rollbacks"))
			if err != nil {
				t.Fatal(err)
			}
			if healthy != tc.healthy || poll != len(tc.logs) || string(rollbacks) != tc.rollbacks {
				t.Fatalf("healthy=%v, observations=%d, rollbacks=%q", healthy, poll, rollbacks)
			}
		})
	}
}
