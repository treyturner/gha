#!/usr/bin/env bash
set -euo pipefail
[[ $GITHUB_EVENT_NAME != pull_request && $GITHUB_EVENT_NAME != pull_request_target ]]
[[ $IMAGE_ID =~ ^sha256:[a-f0-9]{64}$ ]]
[[ $(docker image inspect --format '{{.Id}}' "$CANDIDATE") == "$IMAGE_ID" ]] || {
  echo 'Candidate changed after build' >&2
  exit 1
}
refs=()
while IFS= read -r ref; do
  ref=${ref%$'\r'}
  [[ -n "$ref" ]] || continue
  [[ -z "$REGISTRY" || ${ref%%/*} == "$REGISTRY" ]] || continue
  [[ "$ref" =~ ^(ghcr\.io|forgejo\.treyturner\.info|docker\.io)/[a-z0-9._/-]+:[a-zA-Z0-9_.-]+$ ]] || exit 1
  refs+=("$ref")
done <<< "$REFS"
(( ${#refs[@]} > 0 )) || { echo 'No matching destination' >&2; exit 1; }

for ref in "${refs[@]}"; do
  docker tag "$IMAGE_ID" "$ref"
  # The local image ID may be a config digest. Compare the actual push
  # manifest to independent registry readback, then across destinations.
  pushed=$(docker push "$ref" | tee /dev/stderr | awk '/digest: sha256:/ {print $3}')
  [[ $pushed =~ ^sha256:[a-f0-9]{64}$ ]]
  remote=$(docker buildx imagetools inspect "$ref" --format '{{.Manifest.Digest}}')
  [[ $remote == "$pushed" && $remote == "${EXPECTED:-$pushed}" ]] || {
    echo "Manifest mismatch at $ref" >&2
    exit 1
  }
  EXPECTED=$remote
  printf '%s@%s\n' "$ref" "$remote" >> "$GITHUB_STEP_SUMMARY"
done
echo "digest=$EXPECTED" >> "$GITHUB_OUTPUT"
