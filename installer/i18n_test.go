package main

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"testing"
)

func TestInstallerCatalogs(t *testing.T) {
	for _, required := range []string{"ru", "en"} {
		if len(catalogs[required]) == 0 {
			t.Fatalf("missing catalog %s", required)
		}
	}
	// Контракт аргументов: s — строка, v — ошибка, d — число. Порядок вывода задаёт каталог.
	groups := map[string]string{
		"": `adb_install adb_start_failed adb_unusable autostart_summary build_start choose_stations
			close_console daemon_identical health_marker_missing integration_hint looking_for_stations looking_via_mdns
			meta_push_corrupted meta_stage_failed no_default_route no_stations not_yandex_station
			nothing_to_do pass_station_address payload_missing rollback_prompt rollback_retry rootfs_invalid_df rootfs_missing_mount
			rootfs_writable satellite_not_running satellite_running shell_no_status stock_yandex
			unknown_yandex_device`,
		"s": `adb_downloading autostart_start bad_choice cannot_hash checksum_mismatch command_failed
			daemon_push_corrupted daemon_start deploy_dropbear health_failed health_ok health_start_pending
			http_status init_up_to_date init_written invalid_language_option meta_file_missing meta_probe_failed
			radio_image_missing rootfs_device_mapper rootfs_etc_elsewhere rootfs_kernel_option rootfs_unreadable
			scanning_adb shell_exit station_build_note station_not_root station_unsupported station_unsupported_abi
			unexpected_archive_entry unknown_option usage`,
		"v": `adb_download_failed build_failed input_error mdns_error`,
		"ss": `autostart_keep_init autostart_missing daemon_missing deploy_daemon file_differs file_push_corrupted
			init_not_written init_syntax_failed rollback_done rootfs_still_writable rootkeeper_syntax_failed
			rootkeeper_unhooked unexpected_archive_link`,
		"sv":    `health_unknown meta_install_failed rollback_failed supervisor_ack_failed`,
		"sss":   `autostart_keep_hook init_write_failed rootkeeper_unhook_unsafe`,
		"ssss":  `rootfs_different_filesystems`,
		"dssss": `station_choice_row`,
	}
	contracts := make(map[string]string)
	for signature, keys := range groups {
		for _, key := range strings.Fields(keys) {
			contracts[key] = signature
		}
	}
	directive := regexp.MustCompile(`^%(?:%|\[([1-9][0-9]*)\]([dsv]))`)
	for lang, catalog := range catalogs {
		if lang == "" || baseLanguage(lang) != lang {
			t.Errorf("catalog filename must use a base language code: %q", lang)
		}
		t.Run(lang, func(t *testing.T) {
			for key := range catalog {
				if _, ok := contracts[key]; !ok {
					t.Errorf("unknown catalog key %q", key)
				}
			}
			for key, signature := range contracts {
				format := catalog[key]
				if strings.TrimSpace(format) == "" {
					t.Errorf("missing catalog key %q", key)
					continue
				}
				seen := make([]bool, len(signature))
				for tail := format; ; {
					i := strings.IndexByte(tail, '%')
					if i < 0 {
						break
					}
					tail = tail[i:]
					match := directive.FindStringSubmatch(tail)
					if match == nil {
						t.Errorf("%s: expected an indexed argument or %%%% at %q", key, tail)
						break
					}
					if match[1] != "" {
						index, err := strconv.Atoi(match[1])
						if err != nil || index > len(signature) || signature[index-1] != match[2][0] {
							t.Errorf("%s: invalid argument %s for %q", key, match[0], signature)
						} else {
							seen[index-1] = true
						}
					}
					tail = tail[len(match[0]):]
				}
				args := make([]any, len(signature))
				for i, verb := range signature {
					if !seen[i] {
						t.Errorf("%s: argument %d is missing", key, i+1)
					}
					switch verb {
					case 's':
						args[i] = "/example/file"
					case 'v':
						args[i] = errors.New("underlying error")
					case 'd':
						args[i] = 45
					}
				}
				if got := fmt.Sprintf(format, args...); strings.Contains(got, "%!") {
					t.Errorf("%s: format error: %s", key, got)
				}
			}
		})
	}
}

func TestLanguageArgs(t *testing.T) {
	for _, tc := range []struct {
		name, env, lang string
		args, remaining []string
		valid           bool
	}{
		{"default", "", "ru", nil, nil, true},
		{"unknown-env", "xx", "ru", []string{"-h"}, []string{"-h"}, true},
		{"regional-env", "EN_gb", "en", []string{"--list"}, []string{"--list"}, true},
		{"split", "ru", "en", []string{"--lang", "en", "-h"}, []string{"-h"}, true},
		{"assigned-between-addresses", "en", "ru", []string{"192.0.2.1:1234", "--lang=RU-ru", "192.0.2.2", "-y"}, []string{"192.0.2.1:1234", "192.0.2.2", "-y"}, true},
		{"missing", "en", "en", []string{"--help", "--lang"}, nil, false},
		{"option-is-not-value", "", "ru", []string{"--lang", "--help"}, nil, false},
		{"empty-assigned", "", "ru", []string{"--lang=", "192.0.2.1"}, nil, false},
		{"empty-split", "", "ru", []string{"--lang", ""}, nil, false},
		{"unsupported", "", "ru", []string{"--lang", "xx", "--help"}, nil, false},
		{"repeated", "ru", "en", []string{"--lang", "en", "--help", "--lang=en"}, nil, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			lang, remaining, valid := languageArgs(tc.args, tc.env)
			if lang != tc.lang || valid != tc.valid || !slices.Equal(remaining, tc.remaining) {
				t.Fatalf("languageArgs = (%q, %q, %v), want (%q, %q, %v)", lang, remaining, valid, tc.lang, tc.remaining, tc.valid)
			}
		})
	}
}

func TestChooseStations(t *testing.T) {
	stations := []station{{serial: "first"}, {serial: "second"}, {serial: "third"}}
	for _, answer := range []string{"a", "A", "ALL", "ВСЕ", "Всё"} {
		chosen, err := chooseStations(answer, stations)
		if err != nil || !slices.Equal(chosen, stations) {
			t.Errorf("%q: select all = %v, %v", answer, chosen, err)
		}
	}
	chosen, err := chooseStations("2 1", stations)
	if err != nil || !slices.Equal(chosen, []station{stations[1], stations[0]}) {
		t.Errorf("numeric selection = %v, %v", chosen, err)
	}
	if chosen, err := chooseStations("", stations); err != nil || len(chosen) != 0 {
		t.Errorf("empty selection = %v, %v", chosen, err)
	}
	for _, answer := range []string{"0", "+1", "4", "al"} {
		if chosen, err := chooseStations(answer, stations); err == nil {
			t.Errorf("invalid selection %q accepted: %v", answer, chosen)
		}
	}
}

func TestIntegrationHint(t *testing.T) {
	fresh := station{serial: "first", firstInstall: true}
	update := station{serial: "second"}
	for lang, url := range map[string]string{
		"ru": "https://github.com/Morvex885/pulsar#интеграция-pulsar",
		"en": "https://github.com/Morvex885/pulsar/blob/main/README.en.md#pulsar-integration",
	} {
		for _, tc := range []struct {
			name     string
			chosen   []station
			noEnable bool
			hint     bool
			status   int
			note     string
		}{
			{name: "two-new", chosen: []station{fresh, {serial: "second", firstInstall: true}}, hint: true},
			{name: "mixed", chosen: []station{update, fresh}, hint: true},
			{name: "updates", chosen: []station{update}},
			{name: "no-enable", chosen: []station{fresh}, noEnable: true},
			{name: "error", chosen: []station{fresh, update}, status: 1},
			{name: "lost", chosen: []station{fresh, update}, status: 1, note: "autostart lost"},
			{name: "retained", chosen: []station{fresh, update}, hint: true, note: "old hook retained"},
		} {
			t.Run(lang+"/"+tc.name, func(t *testing.T) {
				out, err := os.CreateTemp(t.TempDir(), "stdout")
				if err != nil {
					t.Fatal(err)
				}
				oldOut, oldOpts, oldLang := os.Stdout, opts, installerLanguage
				t.Cleanup(func() { os.Stdout, opts, installerLanguage = oldOut, oldOpts, oldLang })
				os.Stdout, opts, installerLanguage = out, options{noEnable: tc.noEnable}, lang
				status := installSelected(tc.chosen, func(st station) (bool, string, bool) {
					if st == update {
						return tc.name != "error", tc.note, tc.name == "lost"
					}
					return true, "", false
				})
				if err := out.Close(); err != nil {
					t.Fatal(err)
				}
				data, err := os.ReadFile(out.Name())
				if err != nil {
					t.Fatal(err)
				}
				want := ""
				if tc.hint {
					want = tr("integration_hint") + "\n"
					if !strings.HasSuffix(want, url+"\n") || !strings.Contains(want, "6053") {
						t.Errorf("wrong connection instructions: %q", want)
					}
				}
				if tc.note != "" {
					want += tr("autostart_summary") + "\nsecond: " + tc.note + "\n"
				}
				if status != tc.status || string(data) != want {
					t.Errorf("status=%d, output=%q; want %d, %q", status, data, tc.status, want)
				}
			})
		}
	}
}

func TestInstallerCLI(t *testing.T) {
	const child = "PULSAR_TEST_INSTALLER_CLI"
	for _, tc := range []struct {
		name, env, want string
		args            []string
		status          int
	}{
		{"help-ru", "", "ищет Яндекс Станции", []string{"-h"}, 0},
		{"help-en", "ru", "finds rooted Yandex Stations", []string{"--help", "--lang=en"}, 0},
		{"unknown-option-en", "ru", "Unknown option: --bad", []string{"--bad", "--lang", "EN_us"}, 1},
		{"unknown-language-ru", "", "кодов языка", []string{"--lang=xx", "--help"}, 1},
		{"empty-language-en", "en", "Specify --lang only once", []string{"--lang", ""}, 1},
	} {
		t.Run(tc.name, func(t *testing.T) {
			// В дочернем процессе принимаем только фиксированные аргументы теста, не -args от go test.
			if os.Getenv(child) == tc.name {
				os.Args = append(os.Args[:1], tc.args...)
				os.Exit(run())
			}
			cmd := exec.Command(os.Args[0], "-test.run=^TestInstallerCLI$/^"+tc.name+"$")
			cmd.Dir = t.TempDir()
			cmd.Env = append(os.Environ(), child+"="+tc.name, "PULSAR_LANG="+tc.env, "LANG=en_US.UTF-8", "LC_ALL=en_US.UTF-8")
			output, err := cmd.CombinedOutput()
			code := cmd.ProcessState.ExitCode()
			if code != tc.status || !strings.Contains(string(output), tc.want) {
				t.Fatalf("status=%d (%v), output=%q", code, err, output)
			}
			if tc.status == 0 && !strings.Contains(string(output), "pulsar-install --lang en --help") {
				t.Fatal("missing English help example")
			}
			if (tc.name == "unknown-language-ru" || tc.name == "empty-language-en") && !strings.Contains(string(output), languageChoices()) {
				t.Fatal("missing supported language codes")
			}
		})
	}
}
