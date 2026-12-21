#!/usr/bin/env bash
set -euo pipefail

project="$(cd "$(dirname "$0")/.." && pwd)"
source_dir="$(mktemp -d)"
trap 'rm -rf "$source_dir"' EXIT
revision=1f5c2312cf858541efcfb6cb633addd5b727e744
git -C "$source_dir" init -q
git -C "$source_dir" fetch -q --depth=1 https://github.com/berdyshev/bible-tools.git "$revision"
git -C "$source_dir" checkout -q FETCH_HEAD
(
    cd "$source_dir"
    mkdir -p node_modules/zod
    curl -fsSL https://registry.npmjs.org/zod/-/zod-4.6.7.tgz | tar xz --strip-components=1 -C node_modules/zod
    node scripts/fetch-stepbible.ts
    node scripts/fetch-versification.ts
    node scripts/fetch-lexicons.ts
    node scripts/build-db.ts
)
curl -fsSL -A 'Mozilla/5.0' https://ebible.org/Scriptures/russyn_vpl.zip -o "$source_dir/russyn.zip"
curl -fsSL -A 'Mozilla/5.0' https://ebible.org/Scriptures/rusfb_vpl.zip -o "$source_dir/rusfb.zip"
curl -fsSL https://a.openbible.info/data/cross-references.zip -o "$source_dir/refs.zip"
cd "$project"
mkdir -p data
python3 -m study.build "$source_dir/data/bible.sqlite" "$source_dir/russyn.zip" "$source_dir/rusfb.zip" "$source_dir/refs.zip" data/bible.sqlite
