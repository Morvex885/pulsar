package main

import (
	"regexp"
	"strings"
)

// Lines that start pulsar / dropbear at boot: the body of S99zpulsar. Older installers put the same
// lines into /data/quasar/rootkeeper.sh (removed by unhookRootkeeper).
const (
	hookSat = `[ -x /data/pulsar/boot.sh ] && /data/pulsar/boot.sh </dev/null >/dev/null 2>&1 &`
	hookSSH = `[ -x /data/dropbear/start.sh ] && /data/dropbear/start.sh </dev/null >/dev/null 2>&1 &`
)

// rcS runs /etc/init.d/S??* in order with "start" and waits for each. The name sorts after the
// firmware's S97quasar / S99quasar (S99pulsar would sort before S99quasar). The only file pulsar
// writes outside /data.
const initPath = "/etc/init.d/S99zpulsar"

// initScript returns the content of initPath. rcS has no controlling tty (inittab ::sysinit:), so the
// background hooks get no SIGHUP when it exits.
func initScript(withSSH bool) string {
	var b strings.Builder
	b.WriteString("#!/bin/sh\n")
	b.WriteString("# pulsar autostart, written by pulsar-install; remove to disable autostart.\n")
	b.WriteString("[ \"$1\" = start ] || exit 0\n")
	if withSSH {
		b.WriteString(hookSSH + "\n")
	}
	b.WriteString(hookSat + "\n")
	return b.String()
}

var verityRe = regexp.MustCompile("(?i)verity|dm=")

// rootfsGuard возвращает nil, если в корневую ФС можно писать, иначе — причину запрета:
// dm-verity или устройство device-mapper (запись повредит проверяемый образ),
// либо /etc не на той ФС, что / и прошивка.
func rootfsGuard(cmdline, mapper, df string) *diagnostic {
	for _, tok := range strings.Fields(cmdline) {
		if verityRe.MatchString(tok) {
			return &diagnostic{key: "rootfs_kernel_option", args: []any{tok}}
		}
	}
	var names []string
	for _, n := range strings.Fields(mapper) {
		if n != "control" {
			names = append(names, n)
		}
	}
	if len(names) > 0 {
		return &diagnostic{key: "rootfs_device_mapper", args: []any{strings.Join(names, " ")}}
	}
	rest := df
	if strings.HasPrefix(rest, "Filesystem") {
		_, rest, _ = strings.Cut(rest, "\n")
	}
	// Fields also joins the lines df wraps after a long device name.
	f := strings.Fields(rest)
	if len(f) != 12 {
		return &diagnostic{key: "rootfs_invalid_df"}
	}
	if f[0] != f[6] || f[5] != f[11] {
		return &diagnostic{key: "rootfs_different_filesystems", args: []any{f[0], f[5], f[6], f[11]}}
	}
	if f[5] != "/" {
		return &diagnostic{key: "rootfs_etc_elsewhere", args: []any{f[5]}}
	}
	return nil
}

// rootMountRW reports whether / is mounted read-write according to /proc/mounts. The last entry for
// / wins: an initramfs "rootfs / rootfs rw" line can come before the real one.
func rootMountRW(mounts string) (rw, found bool) {
	for _, l := range strings.Split(mounts, "\n") {
		f := strings.Fields(l)
		if len(f) < 4 || f[1] != "/" {
			continue
		}
		opt, _, _ := strings.Cut(f[3], ",")
		rw, found = opt == "rw", true
	}
	return rw, found
}
