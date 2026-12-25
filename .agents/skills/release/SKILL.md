---
name: release
description: >-
  Выпуск релиза pulsar (тег vX.Y.Z, GitHub release). Только по явной просьбе пользователя. Ключевые слова: release, tag, version bump, git tag, gh release, publish, SHA256SUMS, release assets.
---

# Релиз

Только по явной просьбе пользователя. Контракты (имена ассетов, версия, обновления из HA) —
`docs/development.md`, «CI и релизы» и «Обновления из HA»; правила git — `AGENTS.md`, «Git».

## 1. Предусловия

- Ветка `main`, чистое дерево, `HEAD` = `origin/main` (сначала `git fetch origin`).
- Сверить репозиторий с `git remote get-url origin`, задать `GH_REPO` равным его `owner/repo`
  и экспортировать для всех вызовов `gh`, включая проверку опубликованного релиза.
- Run `build` на этом коммите зелёный:
  `gh run list --branch main --workflow build --commit "$(git rev-parse HEAD)" --limit 1`.
  Не зелёный или его нет — остановиться.

## 2. Проверки

1. `tools/check-authorship.sh $(git describe --tags --abbrev=0 --match 'v*')..HEAD` — код 0.
2. Skill `pre-publish-review` по тому же диапазону (от прошлого тега).

## 3. Версия

`git log --oneline <прошлый тег>..HEAD`: есть `feat:` → minor, иначе patch. Предложить версию
пользователю и дождаться подтверждения.
До тегирования проверить `git diff <прошлый тег> HEAD -- custom_components/pulsar/` и версию
интеграции по `docs/development.md`, «CI и релизы». Если манифест не соответствует этому правилу,
сначала исправить его через PR.

## 4. Заметки и тег

Вызвать навык `release-notes` для выбранной версии и проверенного коммита. Формат аннотации —
`docs/development.md`, «CI и релизы». Во временном каталоге `tmp=$(mktemp -d)` вне репозитория
сохранить основной Markdown в `"$tmp/notes.md"` без предупреждения. В `notice` — точная строка
предупреждения или пустая строка, в `tag` — версия с `v`, в `target` — SHA проверенного коммита.
Текст не исполнять: для записи Markdown использовать файл или heredoc с кавычками на разделителе.
Сохранить каталог до конца проверки релиза и затем удалить.

1. Проверить, что HA получит весь текст. При любой ошибке остановиться. Если текст сократился,
   исправить разметку или сократить обе версии без потери условий и повторить проверку.

   ```sh
   (
     set -eu
     {
       if [ -n "$notice" ]; then printf '%s\n\n' "$notice"; fi
       cat "$tmp/notes.md"
     } > "$tmp/full.md"
     sh tools/ha-release-notes.sh "$notice" "$tmp/full.md" > "$tmp/ha.md"
     cmp "$tmp/full.md" "$tmp/ha.md"
   )
   ```

2. Проверить весь `full.md`, включая ссылки и предупреждение, по правилам приватности `AGENTS.md`.
   Показать пользователю весь текст и дождаться **явного согласования**.
   При изменении текста, версии или целевого коммита повторить подготовку и согласование.
3. Создать локальный тег. `--cleanup=verbatim` сохраняет заголовки Markdown. Проверить аннотацию
   как в CI, но без резервной генерации. При ошибке или расхождении не отправлять тег.

   ```sh
   (
     set -eu
     {
       printf '%s\n\nPulsar-Release-Notes:%s\n' "$tag" "${notice:+ $notice}"
       cat "$tmp/notes.md"
     } > "$tmp/tag.txt"
     git tag -a --cleanup=verbatim -F "$tmp/tag.txt" "$tag" "$target"
     ref="refs/tags/$tag"
     oid=$(git rev-parse --verify "$ref^{tag}")
     trap 'git update-ref -d "$ref" "$oid"' EXIT
     git for-each-ref --format='%(objectname)%0a%(contents:body)' "$ref" > "$tmp/annotation"
     test "$(head -n 1 "$tmp/annotation")" = "$oid"
     sed '1d' "$tmp/annotation" > "$tmp/body"
     sh tools/ha-release-notes.sh --from-tag "$tmp/github.md" < "$tmp/body" > "$tmp/ha.md"
     cmp "$tmp/full.md" "$tmp/github.md"
     cmp "$tmp/full.md" "$tmp/ha.md"
     printf '%s\n' "$oid" > "$tmp/oid"
     trap - EXIT
   )
   ```

4. **Повторное явное подтверждение перед push**: после отправки тег нельзя сдвинуть или удалить.
   Отказ — удалить только проверенный локальный тег:
   `oid=$(cat "$tmp/oid") && git update-ref -d "refs/tags/$tag" "$oid"`.
   При подтверждении сверить и сам объект тега (включая текст), и целевой коммит.
   Отправить именно проверенный объект, даже если во время отправки локальная ссылка изменится:

   ```sh
   oid=$(cat "$tmp/oid") &&
     current=$(git rev-parse --verify "refs/tags/$tag") &&
     test "$current" = "$oid" &&
     actual=$(git rev-parse --verify "$oid^{commit}") &&
     test "$actual" = "$target" &&
     git push origin "$oid:refs/tags/$tag"
   ```

## 5. Контроль

1. Run по тегу (`gh run watch` без ID в неинтерактивной сессии не работает):
   `id=$(gh run list --workflow build --branch vX.Y.Z --limit 1 --json databaseId -q '.[0].databaseId')`,
   затем `gh run watch "$id" --exit-status`. Сразу после push run может ещё не появиться (`id`
   пуст): подождать и повторить `gh run list`.
2. Упал — `gh run view "$id" --log-failed`, сообщить пользователю, релиз не править молча.
3. `gh release view vX.Y.Z --json assets`: набор ассетов — как в `docs/development.md`,
   «CI и релизы», и в `.github/workflows/build.yml`, job `release` (шаг `gh release create`).
   Лишний или недостающий ассет — сообщить пользователю.
4. Сверить страницу релиза с согласованным текстом без учёта конечных переводов строк,
   а файл для HA — побайтно. При ошибке или расхождении сообщить пользователю, ничего не править.

   ```sh
   (
     set -eu
     published=$(gh release view "$tag" --json body --jq .body)
     test "$published" = "$(cat "$tmp/full.md")"
     gh release download "$tag" --pattern release-notes.md --dir "$tmp"
     cmp "$tmp/full.md" "$tmp/release-notes.md"
   )
   ```
