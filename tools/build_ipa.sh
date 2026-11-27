#!/bin/sh
# SPDX-License-Identifier: MIT
# Build an UNSIGNED VCam.ipa (needs a Mac with Xcode + XcodeGen), for people who
# install the app from Windows with Sideloadly / AltStore (they re-sign it with
# their own Apple ID). Output: dist/VCam-<version>-unsigned.ipa
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
VERSION="$(sed -n 's/.*MARKETING_VERSION: "\(.*\)"/\1/p' "$ROOT/ios/project.yml" | head -1)"

cd "$ROOT/ios"
xcodegen generate --quiet
# Command-line settings override ios/Config/Local.xcconfig: no team, generic bundle id.
xcodebuild -project VCam.xcodeproj -scheme VCam -configuration Release \
    -destination 'generic/platform=iOS' -derivedDataPath "$WORK/dd" \
    CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY="" \
    DEVELOPMENT_TEAM="" PRODUCT_BUNDLE_IDENTIFIER=com.example.iphonevcam \
    build -quiet

mkdir -p "$WORK/pkg/Payload" "$ROOT/dist"
cp -R "$WORK/dd/Build/Products/Release-iphoneos/VCam.app" "$WORK/pkg/Payload/"
OUT="$ROOT/dist/VCam-$VERSION-unsigned.ipa"
rm -f "$OUT"
(cd "$WORK/pkg" && zip -qry "$OUT" Payload)
echo "$OUT"
