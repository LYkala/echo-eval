#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
if test -n "${ECJ_JAR:-}"; then
  java -jar "$ECJ_JAR" -proc:none -11 -g:none -d "$out" S50Locale.java
else
  javac --release 11 -proc:none -g:none -d "$out" S50Locale.java
fi
if test -n "${R8_JAR:-}"; then
  java -cp "$R8_JAR" com.android.tools.r8.D8 --min-api 31 --output "$out" "$out/local/s50/S50Locale.class"
else
  d8 --min-api 31 --output "$out" "$out/local/s50/S50Locale.class"
fi
cp "$out/classes.dex" ../../src/echo_eval/s50_local/locale.dex
