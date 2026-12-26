#!/usr/bin/env bash
set -euo pipefail
php=${1:-8.4}
[[ "$php" = 8.2 || "$php" = 8.4 ]]
image=ddev/ddev-webserver:v1.25.6
owner="$(id -u):$(id -g)"
mkdir -p build/cache build/setup
cp composer.json composer.lock build/setup/

# Only the dependency download sees the network. Keep the checkout and host Composer config out.
docker run --rm --entrypoint "php$php" -w /app --user "$owner" -e HOME=/tmp \
  -v "$PWD/build/setup:/app" \
  -v "$PWD/build/cache:/cache" -e COMPOSER_CACHE_DIR=/cache "$image" \
  /usr/local/bin/composer install --no-plugins --no-scripts --download-only --no-interaction --prefer-dist --no-progress
docker run --rm --network=none --entrypoint "php$php" -w /source --user "$owner" -e HOME=/tmp \
  -v "$PWD:/source:ro" -v "$PWD/build:/dist" "$image" \
  /usr/local/bin/composer archive --no-plugins --no-scripts --format=zip --dir=/dist --file=hitkeep-0.1.0
python3 tools/verify-package.py build/hitkeep-0.1.0.zip "$php"
