// pulsar-install finds rooted Yandex Stations on the local network and installs or updates pulsar.
package main

import (
	"bufio"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

const (
	dataDir = "/data/pulsar"
	rkPath  = "/data/quasar/rootkeeper.sh"
)

type options struct {
	ssh, noEnable, yes, list, scan bool
	targets                        []string
}

var (
	opts    options
	root    string // payload: satellite/, ssh/ (release archive or repository checkout)
	adbPath string
	stdin   = bufio.NewReader(os.Stdin)
)

func main() {
	code := run()
	pauseIfOwnConsole()
	os.Exit(code)
}

var errHelp = errors.New("help")

func parseArgs(args []string) (options, error) {
	var o options
	for _, a := range args {
		switch {
		case a == "--ssh":
			o.ssh = true
		case a == "--no-enable":
			o.noEnable = true
		case a == "-y" || a == "--yes":
			o.yes = true
		case a == "--list":
			o.list = true
		case a == "--scan":
			o.scan = true
		case a == "-h" || a == "--help":
			return o, errHelp
		case strings.HasPrefix(a, "-"):
			return o, errors.New(tr("unknown_option", a))
		case strings.Contains(a, ":"):
			o.targets = append(o.targets, a)
		default:
			o.targets = append(o.targets, a+":5555")
		}
	}
	return o, nil
}

// findRoot locates the payload: next to the executable (release archive), else the working
// directory or one of its parents (repository checkout, `go -C installer run .`).
func findRoot() (string, error) {
	has := func(d string) bool {
		// Старый установщик ищет boot.sh уровнем выше и не должен принимать комплект без установки pulsar-meta.
		_, err := os.Stat(filepath.Join(d, "satellite", "deploy", "station", "boot.sh"))
		return err == nil
	}
	if exe, err := os.Executable(); err == nil {
		if exe, err := filepath.EvalSymlinks(exe); err == nil && has(filepath.Dir(exe)) {
			return filepath.Dir(exe), nil
		}
	}
	if d, err := os.Getwd(); err == nil {
		for {
			if has(d) {
				return d, nil
			}
			p := filepath.Dir(d)
			if p == d {
				break
			}
			d = p
		}
	}
	return "", errors.New(tr("payload_missing"))
}

func readLine(prompt string) (string, error) {
	fmt.Fprint(os.Stderr, prompt)
	l, err := stdin.ReadString('\n')
	answer := strings.TrimSpace(l)
	if errors.Is(err, io.EOF) && answer != "" {
		return answer, nil
	}
	return answer, err
}

func chooseStations(answer string, stations []station) ([]station, error) {
	switch strings.ToLower(answer) {
	case "a", "all", "все", "всё":
		return stations, nil
	}
	var chosen []station
	for _, n := range strings.Fields(answer) {
		i, err := strconv.Atoi(n)
		if err != nil || n[0] < '0' || n[0] > '9' || i < 1 || i > len(stations) {
			return nil, errors.New(tr("bad_choice", n))
		}
		chosen = append(chosen, stations[i-1])
	}
	return chosen, nil
}

func run() int {
	lang, args, valid := languageArgs(os.Args[1:], os.Getenv("PULSAR_LANG"))
	installerLanguage = lang
	if !valid {
		fmt.Fprintln(os.Stderr, tr("invalid_language_option", languageChoices()))
		return 1
	}
	var err error
	if opts, err = parseArgs(args); err != nil {
		if err == errHelp {
			fmt.Print(tr("usage", languageChoices()))
			return 0
		}
		fmt.Fprintln(os.Stderr, err)
		return 1
	}
	if root, err = findRoot(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		return 1
	}
	if !findAdb() || !startServer() {
		return 1
	}
	if !opts.list && !build() {
		return 1
	}

	fmt.Println(tr("looking_for_stations"))
	seen := map[string]bool{}
	targets := opts.targets
	if len(targets) == 0 {
		// Already connected network devices first, then mDNS (or the port scan).
		for _, s := range networkDevices() {
			seen[s] = true
			probe(s, false)
		}
		if opts.scan {
			targets = scan()
		} else {
			targets = mdns()
		}
	}
	for _, s := range targets {
		if seen[s] {
			continue
		}
		seen[s] = true
		ours := false
		if !isConnected(s) {
			connect(s)
			ours = true
		}
		probe(s, ours)
	}
	if len(found) == 0 {
		fmt.Println(tr("no_stations"))
		return 1
	}
	if opts.list {
		return 0
	}

	var chosen []station
	if opts.yes {
		chosen = found
	} else {
		ans, err := readLine(tr("choose_stations"))
		if err != nil && !errors.Is(err, io.EOF) {
			fmt.Fprintln(os.Stderr, tr("input_error", err))
			return 1
		}
		if err == nil {
			chosen, err = chooseStations(ans, found)
			if err != nil {
				fmt.Fprintln(os.Stderr, err)
				return 1
			}
		}
	}
	if len(chosen) == 0 {
		fmt.Println(tr("nothing_to_do"))
		return 0
	}

	return installSelected(chosen, installOne)
}

func installSelected(chosen []station, install func(station) (bool, string, bool)) int {
	failed := 0
	firstInstall := false
	var notes []string
	for _, st := range chosen {
		firstInstall = firstInstall || st.firstInstall
		ok, note, lost := install(st)
		if !ok || lost {
			failed = 1
		}
		if note != "" {
			notes = append(notes, st.serial+": "+note)
		}
	}
	if firstInstall && failed == 0 && !opts.noEnable {
		fmt.Println(tr("integration_hint"))
	}
	if len(notes) > 0 {
		fmt.Println(tr("autostart_summary"))
		for _, n := range notes {
			fmt.Println(n)
		}
	}
	return failed
}
