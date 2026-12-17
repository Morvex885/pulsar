package main

import (
	"bufio"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
)

func TestHealthCheckDeferredStart(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("requires an executable shell script")
	}
	oldADB, oldOpts, oldStdin, oldStderr, oldLang := adbPath, opts, stdin, os.Stderr, installerLanguage
	t.Cleanup(func() {
		adbPath, opts, stdin, os.Stderr, installerLanguage = oldADB, oldOpts, oldStdin, oldStderr, oldLang
	})

	const mark = "=== install-marker fixture"
	const pending = "\n=== supervise: Bluetooth metadata unavailable\n"
	const started = pending + "=== start fixture\n"
	crash := []string{pending, started + "=== CRASH\n"}
	for _, tc := range []struct {
		name, lang, input, retry string
		logs                     []string
		yes, healthy, rollback   bool
	}{
		{"still-waiting", "ru", "", "", []string{pending, pending}, true, false, false},
		{"late-start", "en", "", "", []string{pending, started, started}, true, true, false},
		{"crash-after-wait", "en", "no\n", "", crash, true, false, true},
		{"russian-no-in-en", "en", "НЕТ\n", "", crash, false, false, false},
		{"english-no-in-ru", "ru", "n\n", "", crash, false, false, false},
		{"russian-short-no", "ru", "н\n", "", crash, false, false, false},
		{"english-long-no", "en", "No\n", "", crash, false, false, false},
		{"english-short-yes", "en", "y\n", "", crash, false, false, true},
		{"english-long-yes-in-ru", "ru", "YES\n", "", crash, false, false, true},
		{"russian-short-yes", "ru", "д\n", "", crash, false, false, true},
		{"russian-long-yes-at-eof-in-en", "en", "Да", "", crash, false, false, true},
		{"empty-line", "ru", "\n", "", crash, false, false, true},
		{"eof-without-answer", "en", "", "", crash, false, false, false},
		{"eof-after-typo", "ru", "неа", "Введите", crash, false, false, false},
		{"typo-then-no-at-eof", "en", "nope\nno", "Enter y/yes", crash, false, false, false},
		{"typo-then-empty-line", "en", "oops\n\n", "Enter y/yes", crash, false, false, true},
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
			opts = options{yes: tc.yes}
			installerLanguage = tc.lang
			stdin = bufio.NewReader(strings.NewReader(tc.input))
			stderr, err := os.Create(filepath.Join(tmp, "stderr"))
			if err != nil {
				t.Fatal(err)
			}
			os.Stderr = stderr
			t.Cleanup(func() {
				os.Stderr = oldStderr
				stderr.Close()
			})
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
			var wantRollback string
			if tc.rollback {
				wantRollback = "rollback\n"
			}
			if healthy != tc.healthy || poll != len(tc.logs) || string(rollbacks) != wantRollback {
				t.Fatalf("healthy=%v, observations=%d, rollbacks=%q", healthy, poll, rollbacks)
			}
			if tc.retry != "" {
				output, err := os.ReadFile(stderr.Name())
				if err != nil {
					t.Fatal(err)
				}
				prompt := "Roll back to the previous binary?"
				if tc.lang == "ru" {
					prompt = "Откатиться на предыдущий бинарный файл?"
				}
				if !strings.Contains(string(output), tc.retry) || strings.Count(string(output), prompt) != 2 {
					t.Fatalf("expected a retry and two prompts, got:\n%s", output)
				}
			}
		})
	}
}
