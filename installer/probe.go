package main

import (
	"fmt"
	"slices"
	"strings"
)

// Devicetree codename -> name. Only models listed in abis get installed: the daemon drives
// model-specific hardware (mic array + VQE preset, LEDs, clock, inputs).
func modelName(code string) string {
	switch code {
	case "cucumber":
		return "Yandex Station Midi"
	case "plum", "prune":
		return "Yandex Station Lite 2"
	case "station-micro":
		return "Yandex Station Lite"
	case "station-mini2":
		return "Yandex Station Mini 2"
	case "bergamot":
		return "Yandex Station Mini 3"
	case "pickle":
		return "Yandex Station Mini 3 Pro"
	case "yandexmini":
		return "Yandex Station Mini"
	case "station-midi":
		return "Yandex Station 2"
	}
	return ""
}

// abis — ABI userspace, на которых работает прошивка модели, обычная первой; nil — модель не
// поддерживается. Ставится build/<arch>/pulsar для первой ABI, чей динамический загрузчик есть на
// станции. Вторая ABI — только для userspace, действительно встреченного на этой модели: часть
// образов Миди работает с 32-битным userspace на 64-битном ядре (#13), им нужна armhf-сборка
// (ABI alsa-lib этих образов — #14). Лайт, Лайт 2, Мини 2, Мини 3, Мини и Станция 2 — только
// armhf: 64-битного userspace на них не встречали, а aarch64-бинарнику нужна glibc 2.34 — при
// промахе он ушёл бы в crash-цикл и вернул стек Яндекса (при первой установке .prev нет).
// armhf-сборка собрана под glibc 2.23 (как у Мини), userland 2.30 у Лайт, Лайт 2, Мини 2, Мини 3 и
// Станции 2 её тоже запускает. Мини 3 Про — только aarch64: на ней встречали лишь 64-битный
// userland (glibc 2.36).
func abis(code string) []string {
	switch code {
	case "cucumber":
		return []string{"aarch64", "armhf"}
	case "pickle":
		return []string{"aarch64"}
	case "plum", "prune", "station-micro", "station-mini2", "bergamot", "yandexmini", "station-midi":
		return []string{"armhf"}
	}
	return nil
}

// archOf picks the model's first ABI whose loader is on the station (loaders: the words the
// loader probe printed). "" = none of the model's ABIs: skip the station.
func archOf(code string, loaders []string) string {
	for _, a := range abis(code) {
		if slices.Contains(loaders, a) {
			return a
		}
	}
	return ""
}

// quasarDeviceType returns the "deviceType" string of quasar.cfg, the firmware's own model
// marker. It is deliberately a tiny parser: the file is JSON-like and only this key is needed.
func quasarDeviceType(cfg string) string {
	const key = `"deviceType"`
	i := strings.Index(cfg, key)
	if i < 0 {
		return ""
	}
	rest, ok := strings.CutPrefix(strings.TrimSpace(cfg[i+len(key):]), ":")
	if !ok {
		return ""
	}
	rest, ok = strings.CutPrefix(strings.TrimSpace(rest), `"`)
	if !ok {
		return ""
	}
	if j := strings.IndexByte(rest, '"'); j >= 0 {
		return rest[:j]
	}
	return ""
}

// hasZigbee: the model has the Zigbee radio the daemon can run as a router (radio/), so the router
// firmware image is installed next to the daemon.
func hasZigbee(code string) bool { return code == "cucumber" }

type station struct {
	serial, arch, code string
	zigbee             bool
	firstInstall       bool
}

// found: installable stations, in the order printed by probe.
var found []station

// stationCode picks the model from the devicetree compatible list (NUL-separated, one entry per
// line or space-separated here). The first entry with a supported codename wins: the list starts
// with board-specific variants, e.g. "yandex,cucumber-dvt2" before "yandex,cucumber" on the Midi.
// The first codename is returned even when nothing is supported, so that probe can name the
// unknown device.
func stationCode(compat string) (string, bool) {
	var first string
	for _, entry := range strings.Fields(compat) {
		code, ok := strings.CutPrefix(entry, "yandex,")
		if !ok || code == "" {
			continue
		}
		if first == "" {
			first = code
		}
		if abis(code) != nil {
			return code, true
		}
	}
	return first, false
}

// probe prints one status line for s and records it in found if it is installable. A device we
// connected to ourselves is disconnected again when it is not.
func probe(s string, ours bool) {
	skip := func(msg string) {
		fmt.Printf("  %s: %s\n", s, msg)
		if ours {
			disconnect(s)
		}
	}
	compat, err := sh(s, `tr '\0' '\n' </proc/device-tree/compatible`)
	if err != nil {
		skip(tr("adb_unusable"))
		return
	}
	code, supported := stationCode(compat)
	if code == "" {
		// The first-generation Mini has no yandex,* compatible entry. axg_s420_v03 is an
		// Amlogic reference board, not a Yandex marker: require quasar.cfg's deviceType too
		// (the daemon and boot.sh use the same pair).
		dtid, _ := sh(s, `tr -d '\0' </proc/device-tree/amlogic-dt-id`)
		cfg, _ := sh(s, `cat /system/vendor/quasar/quasar.cfg 2>/dev/null`)
		if dtid == "axg_s420_v03" && quasarDeviceType(cfg) == "yandexmini" {
			code = "yandexmini"
			supported = true
		}
	}
	if code == "" {
		skip(tr("not_yandex_station"))
		return
	}
	name := modelName(code)
	if name == "" {
		name = tr("unknown_yandex_device")
	}
	name += " (" + code + ")"
	if !supported {
		skip(tr("station_unsupported", name))
		return
	}
	if uid, _ := sh(s, "id -u"); uid != "0" {
		skip(tr("station_not_root", name))
		return
	}
	// `; true`: a missing loader is not an error. Without it the last [ -x ] exits 1 on a
	// normal Midi (no armhf loader) and sh() reports a failure that is not an adb failure.
	loaders, err := sh(s, `[ -x /lib/ld-linux-aarch64.so.1 ] && echo aarch64; [ -x /lib/ld-linux-armhf.so.3 ] && echo armhf; true`)
	if err != nil {
		skip(tr("adb_unusable"))
		return
	}
	arch := archOf(code, strings.Fields(loaders))
	if arch == "" {
		skip(tr("station_unsupported_abi", name))
		return
	}
	st := station{serial: s, arch: arch, code: code, zigbee: hasZigbee(code)}
	var state string
	if _, err := sh(s, "pidof pulsar >/dev/null"); err == nil {
		state = tr("satellite_running")
	} else if _, err := sh(s, "[ -x "+dataDir+"/pulsar ]"); err == nil {
		state = tr("satellite_not_running")
	} else {
		state = tr("stock_yandex")
		st.firstInstall = true
	}
	found = append(found, st)
	note := ""
	if arch != abis(code)[0] {
		note = tr("station_build_note", arch)
	}
	fmt.Println(tr("station_choice_row", len(found), s, name, state, note))
}
