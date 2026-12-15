package main

import (
	"embed"
	"encoding/json"
	"fmt"
	"maps"
	"slices"
	"strings"
)

//go:embed translations/*.json
var translations embed.FS

var catalogs = loadCatalogs()
var installerLanguage = "ru"

func loadCatalogs() map[string]map[string]string {
	entries, err := translations.ReadDir("translations")
	if err != nil {
		panic(err)
	}
	catalogs := make(map[string]map[string]string, len(entries))
	for _, entry := range entries {
		data, err := translations.ReadFile("translations/" + entry.Name())
		if err != nil {
			panic(err)
		}
		var catalog map[string]string
		if err := json.Unmarshal(data, &catalog); err != nil {
			panic(err)
		}
		catalogs[strings.TrimSuffix(entry.Name(), ".json")] = catalog
	}
	return catalogs
}

func baseLanguage(value string) string {
	if i := strings.IndexAny(value, "-_"); i >= 0 {
		value = value[:i]
	}
	return strings.ToLower(value)
}

// Сначала разбираем язык, чтобы справка и ошибки остальных флагов не зависели от порядка.
func languageArgs(args []string, env string) (lang string, remaining []string, valid bool) {
	lang = baseLanguage(env)
	if _, ok := catalogs[lang]; !ok {
		lang = "ru"
	}
	for i, arg := range args {
		flag, value, assigned := strings.Cut(arg, "=")
		if flag != "--lang" {
			continue
		}
		next := i + 1
		if !assigned && next < len(args) {
			value = args[next]
			next++
		}
		value = baseLanguage(value)
		if _, ok := catalogs[value]; !ok {
			return lang, nil, false
		}
		lang = value
		// Остальные флаги оставляем нетронутыми, но до выдачи справки ищем повтор языка.
		for _, rest := range args[next:] {
			if rest == "--lang" || strings.HasPrefix(rest, "--lang=") {
				return lang, nil, false
			}
		}
		return lang, slices.Concat(args[:i], args[next:]), true
	}
	return lang, args, true
}

func languageChoices() string {
	return strings.Join(slices.Sorted(maps.Keys(catalogs)), ", ")
}

func tr(key string, args ...any) string {
	format := catalogs[installerLanguage][key]
	if format == "" {
		format = catalogs["en"][key]
	}
	if format == "" {
		panic("missing installer translation: " + key)
	}
	return fmt.Sprintf(format, args...)
}

// Причина отказа остаётся кодом с данными до границы вывода.
type diagnostic struct {
	key  string
	args []any
}

func (d diagnostic) Error() string { return tr(d.key, d.args...) }
