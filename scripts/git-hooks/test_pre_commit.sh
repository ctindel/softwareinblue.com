#!/usr/bin/env bash
# Throwaway-repo tests for the pre-commit hook. Every case runs in a fresh
# mktemp repo with a COPY of the hook; the real repo is never touched.
# All secret values here are obviously fake.
#
# Usage: bash test_pre_commit.sh            (tests scripts/git-hooks/pre-commit next to this file)
#        HOOK=/path/to/pre-commit bash test_pre_commit.sh
set -u

HOOK=${HOOK:-$(cd "$(dirname "$0")" && pwd)/pre-commit}
if [ ! -f "$HOOK" ]; then
  echo "hook not found: $HOOK" >&2
  exit 1
fi

pass=0
fail=0
status=""

# Fake values only. Any of these appearing in hook output is a leak.
CANARY_VALUES="abc123fake zq9leakcanary"

# new_repo: fresh mktemp repo with a COPY of the hook and a passing user.email
new_repo() {
  local d
  d=$(mktemp -d) || exit 1
  git -C "$d" init -q
  git -C "$d" config user.email chad@tindel.net
  git -C "$d" config user.name test
  cp "$HOOK" "$d/.git/hooks/pre-commit"
  chmod +x "$d/.git/hooks/pre-commit"
  printf '%s' "$d"
}

# run_case NAME EXPECT RELPATH CONTENT [FORCE]
#   EXPECT: ALLOW or BLOCK. FORCE=force adds with git add -f.
#   Fails if any canary value appears in the hook's output.
run_case() {
  local name="$1" expect="$2" rel="$3" content="$4" mode="${5:-}"
  local d err rc got v leaked=0
  d=$(new_repo)
  mkdir -p "$d/$(dirname "$rel")"
  printf '%s\n' "$content" > "$d/$rel"
  if [ "$mode" = force ]; then
    git -C "$d" add -f -- "$rel"
  else
    git -C "$d" add -- "$rel"
  fi
  err="$d/stderr.txt"
  git -C "$d" commit -q -m "test $name" >"$d/stdout.txt" 2>"$err"
  rc=$?
  if [ "$rc" -eq 0 ]; then got=ALLOW; else got=BLOCK; fi
  for v in $CANARY_VALUES; do
    if grep -q "$v" "$err" "$d/stdout.txt"; then leaked=1; fi
  done
  if [ "$got" = "$expect" ] && [ "$leaked" -eq 0 ]; then
    pass=$((pass + 1)); status=PASS
  else
    fail=$((fail + 1)); status=FAIL
  fi
  if [ "$leaked" -eq 1 ]; then status="FAIL(value leaked)"; fi
  echo "[$status] $name: expected $expect, got $got (exit $rc)"
  if [ -s "$err" ]; then sed 's/^/    stderr| /' "$err"; fi
  rm -rf "$d"
}

# ---- env files (unchanged from the first round) ----------------------------
run_case "committing .env (force-added)"        BLOCK  .env              "X=1" force
run_case "committing a.env"                      BLOCK  a.env             "X=1"
run_case "committing .env.local (force-added)"   BLOCK  .env.local        "X=1" force
run_case "committing .env.example"               ALLOW  .env.example      "X="
run_case "committing a normal file"              ALLOW  README.md         "hello"
run_case "committing .env.sample"                ALLOW  .env.sample       "X="
run_case "committing x.env.template"             ALLOW  x.env.template    "X="
run_case "committing nested env with space"      BLOCK  "dir/my .env"     "X=1"

# ---- secret assignments: BLOCK ---------------------------------------------
run_case "unquoted NAME=abc"                     BLOCK  config.txt  'BUFFER_API_KEY=abc123fake'
run_case "export NAME=abc"                       BLOCK  config.sh   'export ASANA_PAT=abc123fake'
run_case "double-quoted NAME=\"abc\""            BLOCK  config.txt  'BUFFER_API_KEY="abc123fake"'
run_case "single-quoted NAME='abc'"              BLOCK  config.txt  "BUFFER_API_KEY='abc123fake'"
run_case "spaces around = : NAME = \"abc\""      BLOCK  config.txt  'BUFFER_API_KEY = "abc123fake"'
run_case "export NAME=\"abc\""                   BLOCK  config.sh   'export POSTIZ_TOKEN="abc123fake"'
run_case "export NAME='abc'"                     BLOCK  config.sh   "export GITHUB_TOKEN='abc123fake'"
run_case "JSON inline \"NAME\": \"abc\""         BLOCK  config.json '{"BUFFER_API_KEY": "abc123fake"}'
run_case "JSON multi-line \"NAME\": \"abc\","    BLOCK  config.json '"ASANA_PAT": "abc123fake",'
run_case "YAML NAME: abc (unquoted)"             BLOCK  config.yml  'BUFFER_API_KEY: abc123fake'
run_case "YAML NAME: \"abc\" (quoted)"           BLOCK  config.yml  'GITHUB_TOKEN: "abc123fake"'
run_case "YAML NAME: 'abc' (single-quoted)"      BLOCK  config.yml  "SPOTIFY_PASSWORD: 'abc123fake'"
# every name in the list, quoted form
for n in BUFFER_API_KEY ASANA_PAT POSTIZ_TOKEN GITHUB_TOKEN SPOTIFY_PASSWORD; do
  run_case "name list: $n quoted"                BLOCK  config.txt  "$n=\"abc123fake\""
done
# near misses that must still block
run_case "near-miss: xx is not a placeholder"    BLOCK  config.txt  'BUFFER_API_KEY=xx'
run_case "near-miss: changeme-now is not changeme" BLOCK config.txt 'BUFFER_API_KEY="changeme-now"'
run_case "near-miss: your-token (hyphen)"        BLOCK  config.txt  'BUFFER_API_KEY=your-token'
run_case "value with inner spaces stripped"      BLOCK  config.txt  'BUFFER_API_KEY="  abc123fake  "'
run_case "leftmost occurrence is ignored, later literal caught" BLOCK config.txt 'echo "$BUFFER_API_KEY"; BUFFER_API_KEY=abc123fake'

# ---- secret assignments: ALLOW ---------------------------------------------
run_case "empty NAME="                           ALLOW  config.txt  'BUFFER_API_KEY='
run_case "empty NAME=\"\""                       ALLOW  config.txt  'BUFFER_API_KEY=""'
run_case "empty NAME=''"                         ALLOW  config.txt  "BUFFER_API_KEY=''"
run_case "empty NAME= \"\" (space)"              ALLOW  config.txt  'BUFFER_API_KEY= ""'
run_case "whitespace-only NAME=\" \""            ALLOW  config.txt  'BUFFER_API_KEY=" "'
run_case "YAML empty NAME:"                      ALLOW  config.yml  'BUFFER_API_KEY:'
run_case "ref NAME=\"\$NAME\""                   ALLOW  config.txt  'BUFFER_API_KEY="$BUFFER_API_KEY"'
run_case "ref NAME=\${X}"                        ALLOW  config.txt  'BUFFER_API_KEY=${X}'
run_case "ref export NAME=\$X"                   ALLOW  config.sh   'export ASANA_PAT=$ASANA_PAT'
run_case "ref YAML NAME: \${{ secrets.X }}"      ALLOW  config.yml  'GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}'
run_case "placeholder NAME=<token>"              ALLOW  config.txt  'BUFFER_API_KEY=<token>'
run_case "placeholder NAME=\"<token>\""          ALLOW  config.txt  'BUFFER_API_KEY="<token>"'
run_case "placeholder your_token_here"           ALLOW  config.txt  'BUFFER_API_KEY=your_token_here'
run_case "placeholder \"YOUR_TOKEN\" (case)"     ALLOW  config.txt  'BUFFER_API_KEY="YOUR_TOKEN"'
run_case "placeholder changeme"                  ALLOW  config.txt  'BUFFER_API_KEY=changeme'
run_case "placeholder \"ChangeMe\" (case)"       ALLOW  config.txt  'BUFFER_API_KEY="ChangeMe"'
run_case "placeholder xxx"                       ALLOW  config.txt  'BUFFER_API_KEY=xxx'
run_case "placeholder XXXXXXXX (case)"           ALLOW  config.txt  'BUFFER_API_KEY=XXXXXXXX'
run_case "placeholder REDACTED"                  ALLOW  config.txt  'BUFFER_API_KEY=REDACTED'
run_case "placeholder \"redacted\" (case)"       ALLOW  config.txt  'BUFFER_API_KEY="redacted"'
run_case "placeholder placeholder"               ALLOW  config.txt  'BUFFER_API_KEY=placeholder'
run_case "placeholder PLACEHOLDER (case)"        ALLOW  config.txt  'BUFFER_API_KEY=PLACEHOLDER'
run_case "JSON placeholder \"NAME\": \"<token>\"" ALLOW config.json '{"BUFFER_API_KEY": "<token>"}'
run_case "YAML placeholder NAME: changeme"       ALLOW  config.yml  'BUFFER_API_KEY: changeme'
run_case "YAML placeholder \"your_pat\""         ALLOW  config.yml  'ASANA_PAT: "your_pat"'

# ---- pre-existing cases, updated --------------------------------------------
# Round one expected this quoted form to ALLOW (documented as a regex limit).
# The requirement is now that quoted literals are caught, so it is BLOCK.
run_case "quoted literal POSTIZ_TOKEN=\"abc\" (was ALLOW, now BLOCK)" BLOCK config.txt 'POSTIZ_TOKEN="abc123fake"'
run_case "secret literal via export ASANA_PAT"   BLOCK  config.sh   'export ASANA_PAT=fakevalue'
run_case "secret literal BUFFER_API_KEY=abc123fake" BLOCK config.txt 'BUFFER_API_KEY=abc123fake'
run_case "secret empty BUFFER_API_KEY="          ALLOW  config.txt  'BUFFER_API_KEY='

# ---- env templates (.env in name + .example/.sample/.template) -------------
# No values at all: placeholders and $-references are NOT exempt here.
run_case "template A= (empty)"                       ALLOW  .env.example   'A='
run_case "template A=\"\" (empty double quotes)"      ALLOW  .env.example   'A=""'
run_case "template A='' (empty single quotes)"        ALLOW  .env.example   "A=''"
run_case "template export A= (empty)"                 ALLOW  .env.example   'export A='
run_case "template A= # note (inline comment)"        ALLOW  .env.example   'A= # note'
run_case "template comment line # note"               ALLOW  .env.example   '# note'
run_case "template blank line"                        ALLOW  .env.example   ''
run_case "template A=changeme"                        BLOCK  .env.example   'A=changeme'
run_case "template A=<your key>"                      BLOCK  .env.example   'A=<your key>'
run_case "template A=\$X"                             BLOCK  .env.example   'A=$X'
run_case "template A=abc123fake"                      BLOCK  .env.example   'A=abc123fake'
run_case "template A=\"abc123fake\" (quoted)"         BLOCK  .env.example   'A="abc123fake"'
run_case "template export A=abc123fake"              BLOCK  .env.example   'export A=abc123fake'
run_case "template A: abc123fake (YAML form)"        BLOCK  .env.example   'A: abc123fake'
run_case "template JSON \"A\": \"abc123fake\""        BLOCK  .env.example   '"A": "abc123fake"'
run_case "template named secret BUFFER_API_KEY=changeme" BLOCK .env.example 'BUFFER_API_KEY=changeme'
run_case "prod.env.example A=abc123fake"             BLOCK  prod.env.example 'A=abc123fake'
run_case "x.env.template A=changeme"                 BLOCK  x.env.template 'A=changeme'
run_case "x.env.sample A=\$X"                         BLOCK  x.env.sample   'A=$X'
run_case "config.example A=changeme (not an env template: placeholder ok)" ALLOW config.example 'A=changeme'

# leak check for templates: values must never print
d=$(new_repo)
printf '%s\n' 'A="zq9leakcanary"' 'export B=zq9leakcanary' 'C: zq9leakcanary' > "$d/prod.env.example"
git -C "$d" add -- prod.env.example
git -C "$d" commit -q -m template-leak-check >"$d/stdout.txt" 2>"$d/stderr.txt"
rc=$?
if [ "$rc" -eq 0 ]; then
  fail=$((fail + 1)); echo "[FAIL] template leak check: template was not blocked"
elif grep -q 'zq9leakcanary' "$d/stderr.txt" "$d/stdout.txt"; then
  fail=$((fail + 1)); echo "[FAIL] template leak check: secret value printed by hook"
elif [ "$(grep -c '^  prod.env.example:[0-9]* (' "$d/stderr.txt")" -eq 3 ]; then
  pass=$((pass + 1)); echo "[PASS] template leak check: all 3 forms blocked, no value printed (exit $rc). Hook output:"
  sed 's/^/    stderr| /' "$d/stderr.txt"
else
  fail=$((fail + 1)); echo "[FAIL] template leak check: expected 3 flagged lines, got:"
  sed 's/^/    stderr| /' "$d/stderr.txt"
fi
rm -rf "$d"

# ---- leak check: many forms in one commit, values must never print ----------
d=$(new_repo)
cat > "$d/config.multi" <<'EOF'
BUFFER_API_KEY="zq9leakcanary"
{"ASANA_PAT": "zq9leakcanary"}
GITHUB_TOKEN: zq9leakcanary
export POSTIZ_TOKEN='zq9leakcanary'
SPOTIFY_PASSWORD = zq9leakcanary
EOF
git -C "$d" add -- config.multi
git -C "$d" commit -q -m leak-check >"$d/stdout.txt" 2>"$d/stderr.txt"
rc=$?
if [ "$rc" -eq 0 ]; then
  fail=$((fail + 1)); echo "[FAIL] leak check: multi-form file was not blocked"
elif grep -q 'zq9leakcanary' "$d/stderr.txt" "$d/stdout.txt"; then
  fail=$((fail + 1)); echo "[FAIL] leak check: secret value printed by hook"
elif [ "$(grep -c '^  config.multi:[0-9]* (' "$d/stderr.txt")" -eq 5 ]; then
  pass=$((pass + 1)); echo "[PASS] leak check: all 5 forms blocked, no value printed (exit $rc). Hook output:"
  sed 's/^/    stderr| /' "$d/stderr.txt"
else
  fail=$((fail + 1)); echo "[FAIL] leak check: expected 5 flagged lines, got:"
  sed 's/^/    stderr| /' "$d/stderr.txt"
fi
rm -rf "$d"

# ---- generic secret-named variables (keyword in NAME, not just the list) ----
run_case "kw SECRET: JWT_SECRET_KEY=\"abc\""          BLOCK  config.txt  'JWT_SECRET_KEY="abc123fake"'
run_case "kw SECRET: GOOGLE_CLIENT_SECRET=abc"        BLOCK  config.txt  'GOOGLE_CLIENT_SECRET=abc123fake'
run_case "kw PASSWORD: DB_PASSWORD='abc'"             BLOCK  config.txt  "DB_PASSWORD='abc123fake'"
run_case "kw PASSWD: export MY_PASSWD=abc"            BLOCK  config.sh   'export MY_PASSWD=abc123fake'
run_case "kw API_KEY: YAML STRIPE_API_KEY: abc"       BLOCK  config.yml  'STRIPE_API_KEY: abc123fake'
run_case "kw APIKEY: SERVICE_APIKEY=abc"              BLOCK  config.txt  'SERVICE_APIKEY=abc123fake'
run_case "kw SECRET+ACCESS_KEY: AWS_SECRET_ACCESS_KEY" BLOCK config.txt  'AWS_SECRET_ACCESS_KEY=abc123fake'
run_case "kw TOKEN: SLACK_BOT_TOKEN=abc"              BLOCK  config.txt  'SLACK_BOT_TOKEN=abc123fake'
run_case "kw PRIVATE_KEY: TLS_PRIVATE_KEY=abc"        BLOCK  config.txt  'TLS_PRIVATE_KEY=abc123fake'
run_case "kw ACCESS_KEY: S3_ACCESS_KEY=abc"           BLOCK  config.txt  'S3_ACCESS_KEY=abc123fake'
run_case "kw CREDENTIAL: GCP_CREDENTIALS=abc"         BLOCK  config.txt  'GCP_CREDENTIALS=abc123fake'
run_case "kw AUTH_KEY: WEBHOOK_AUTH_KEY=abc"          BLOCK  config.txt  'WEBHOOK_AUTH_KEY=abc123fake'
run_case "kw ENCRYPTION_KEY: DATA_ENCRYPTION_KEY=abc" BLOCK  config.txt  'DATA_ENCRYPTION_KEY=abc123fake'
run_case "kw SIGNING_KEY: JWT_SIGNING_KEY=abc"        BLOCK  config.txt  'JWT_SIGNING_KEY=abc123fake'
run_case "kw JSON \"JWT_SECRET_KEY\": \"abc\""        BLOCK  config.json '{"JWT_SECRET_KEY": "abc123fake"}'
run_case "kw spaced DB_PASSWORD = \"abc\""            BLOCK  config.txt  'DB_PASSWORD = "abc123fake"'
run_case "kw after a non-secret assignment on the line" BLOCK config.txt 'FOO=1 DB_PASSWORD=abc123fake'
run_case "kw near-miss: DB_PASSWORD_HASH is secret-named" BLOCK config.txt 'DB_PASSWORD_HASH=abc123fake'
run_case "kw suffix exemption does not hide ..._NAMESPACE_TOKEN" BLOCK config.txt 'NAME_TOKEN=abc123fake'
# exempt suffixes: allowed even with a literal value
run_case "exempt TOKEN_TYPE=bearer"                   ALLOW  config.txt  'TOKEN_TYPE=bearer'
run_case "exempt PASSWORD_FIELD=password"             ALLOW  config.txt  'PASSWORD_FIELD=password'
run_case "exempt JWT_ALGORITHM=HS256"                 ALLOW  config.txt  'JWT_ALGORITHM=HS256'
run_case "exempt ACCESS_TOKEN_EXPIRE_MINUTES=30"      ALLOW  config.txt  'ACCESS_TOKEN_EXPIRE_MINUTES=30'
run_case "exempt REFRESH_TOKEN_EXPIRE_DAYS=7"         ALLOW  config.txt  'REFRESH_TOKEN_EXPIRE_DAYS=7'
run_case "exempt SESSION_TOKEN_TTL=3600"              ALLOW  config.txt  'SESSION_TOKEN_TTL=3600'
run_case "exempt SECRET_LENGTH=32"                    ALLOW  config.txt  'SECRET_LENGTH=32'
run_case "exempt TOKEN_URL_PATH=/token"               ALLOW  config.txt  'TOKEN_URL_PATH=/token'
run_case "exempt TOKEN_HEADER=Authorization"          ALLOW  config.txt  'TOKEN_HEADER=Authorization'
run_case "exempt API_KEY_NAME=x-api-key"              ALLOW  config.txt  'API_KEY_NAME=x-api-key'
run_case "exempt TOKEN_ENDPOINT=https://x/token"      ALLOW  config.txt  'TOKEN_ENDPOINT=https://x.example/token'
run_case "exempt SECRET_FILE=/run/secrets/x"          ALLOW  config.txt  'SECRET_FILE=/run/secrets/x'
run_case "exempt SECRET_PATH=/x"                      ALLOW  config.txt  'SECRET_PATH=/x'
run_case "exempt SECRET_DIR=/x"                       ALLOW  config.txt  'SECRET_DIR=/x'
run_case "exempt PASSWORD_ENABLED=true"               ALLOW  config.txt  'PASSWORD_ENABLED=true'
run_case "exempt PASSWORD_MIN=8 / _MAX / _COUNT / _SIZE" ALLOW config.txt 'PASSWORD_MIN=8
PASSWORD_MAX=64
TOKEN_COUNT=3
TOKEN_SIZE=16'
run_case "exempt suffix, YAML TOKEN_TYPE: bearer"     ALLOW  config.yml  'TOKEN_TYPE: bearer'
# same value rules as the list: empty / reference / placeholder allowed
run_case "kw empty JWT_SECRET_KEY="                   ALLOW  config.txt  'JWT_SECRET_KEY='
run_case "kw empty DB_PASSWORD=\"\""                  ALLOW  config.txt  'DB_PASSWORD=""'
run_case "kw ref DB_PASSWORD=\$DB_PASSWORD"           ALLOW  config.txt  'DB_PASSWORD=$DB_PASSWORD'
run_case "kw ref YAML STRIPE_API_KEY: \${{ secrets.X }}" ALLOW config.yml 'STRIPE_API_KEY: ${{ secrets.STRIPE }}'
run_case "kw placeholder JWT_SECRET_KEY=changeme"     ALLOW  config.txt  'JWT_SECRET_KEY=changeme'
run_case "kw placeholder SLACK_BOT_TOKEN=<token>"     ALLOW  config.txt  'SLACK_BOT_TOKEN=<token>'
run_case "kw placeholder DB_PASSWORD=your_password"   ALLOW  config.txt  'DB_PASSWORD=your_password'
run_case "kw placeholder STRIPE_API_KEY=xxx"          ALLOW  config.txt  'STRIPE_API_KEY=xxx'
run_case "kw placeholder GOOGLE_CLIENT_SECRET=REDACTED" ALLOW config.txt 'GOOGLE_CLIENT_SECRET=REDACTED'
# lowercase names: see "round 3" below (quoted literals blocked, unquoted allowed)
# generic names in env templates stay governed by the template rule
run_case "template JWT_SECRET_KEY=abc"                BLOCK  .env.example 'JWT_SECRET_KEY=abc123fake'
run_case "template JWT_SECRET_KEY= (empty)"           ALLOW  .env.example 'JWT_SECRET_KEY='
run_case "template TOKEN_TYPE=bearer (value, any name)" BLOCK .env.example 'TOKEN_TYPE=bearer'

# ---- credentials embedded in connection URLs --------------------------------
run_case "url mongodb://u:abc@h"                      BLOCK  config.txt  'MONGO=mongodb://user:abc123fake@host:27017/db'
run_case "url mongodb+srv://u:abc@h"                  BLOCK  config.yml  'uri: mongodb+srv://user:abc123fake@c.example.net/db'
run_case "url redis://u:abc@h"                        BLOCK  config.txt  'CACHE=redis://user:abc123fake@host:6379/0'
run_case "url rediss://:abc@h (empty user)"           BLOCK  config.txt  'CACHE=rediss://:abc123fake@host:6380/0'
run_case "url postgres://u:abc@h"                     BLOCK  config.txt  'DB=postgres://user:abc123fake@host/db'
run_case "url postgresql://u:abc@h in code"           BLOCK  app.py      'engine = create_engine("postgresql://user:abc123fake@host/db")'
run_case "url mysql://u:abc@h"                        BLOCK  config.txt  'DB=mysql://user:abc123fake@host/db'
run_case "url amqp://u:abc@h"                         BLOCK  config.txt  'MQ=amqp://user:abc123fake@host:5672/'
run_case "url second URL on the line has creds"       BLOCK  config.txt  'a=redis://host:6379 b=postgres://user:abc123fake@host/db'
run_case "url empty password postgres://u:@h"         ALLOW  config.txt  'DB=postgres://user:@host/db'
run_case "url no password postgres://u@h"             ALLOW  config.txt  'DB=postgres://user@host/db'
run_case "url \$ref password"                         ALLOW  config.txt  'DB=postgres://user:$DB_PASS@host/db'
run_case "url \${ref} password"                       ALLOW  config.txt  'DB=postgres://user:${DB_PASS}@host/db'
run_case "url {format} password"                      ALLOW  app.py      'u = f"postgres://{user}:{password}@host/db"'
run_case "url %s password"                            ALLOW  app.py      'u = "postgres://%s:%s@host/db"'
run_case "url placeholder changeme"                   ALLOW  config.txt  'DB=postgres://user:changeme@host/db'
run_case "url placeholder password"                   ALLOW  config.txt  'DB=postgres://user:password@host/db'
run_case "url placeholder xxx"                        ALLOW  config.txt  'DB=postgres://user:xxx@host/db'
run_case "url placeholder <pw>"                       ALLOW  config.txt  'DB=postgres://user:<pw>@host/db'
run_case "url host:port only redis://host:6379"       ALLOW  config.txt  'CACHE=redis://host:6379/0'
run_case "url @ later in query, no creds"             ALLOW  config.txt  'DB=postgres://host:5432/db?email=a@b.example'
run_case "url scheme not in list (https://u:abc@h)"   ALLOW  config.txt  'U=https://user:abc123fake@host/'
run_case "url in env template: value rule applies"    BLOCK  .env.example 'DB=postgres://user:changeme@host/db'
run_case "url in env template comment is allowed"     ALLOW  .env.example '# example: postgres://user:abc123fake@host/db'

# leak check for the new classes: one hit line per offending line, no values
d=$(new_repo)
cat > "$d/config.new" <<'EOF'
JWT_SECRET_KEY="zq9leakcanary"
DB_PASSWORD: zq9leakcanary
export STRIPE_API_KEY='zq9leakcanary'
{"SLACK_BOT_TOKEN": "zq9leakcanary"}
DATABASE_URL=postgres://u:zq9leakcanary@h/db
uri: mongodb+srv://u:zq9leakcanary@c.example/db
TOKEN_TYPE=zq9leakcanary
EOF
git -C "$d" add -- config.new
git -C "$d" commit -q -m leak-check-new >"$d/stdout.txt" 2>"$d/stderr.txt"
rc=$?
if [ "$rc" -eq 0 ]; then
  fail=$((fail + 1)); echo "[FAIL] leak check (keyword+URL): file was not blocked"
elif grep -q 'zq9leakcanary' "$d/stderr.txt" "$d/stdout.txt"; then
  fail=$((fail + 1)); echo "[FAIL] leak check (keyword+URL): secret value printed by hook"
elif [ "$(grep -c '^  config.new:[0-9]* (' "$d/stderr.txt")" -eq 6 ] && grep -q '(URL credentials)' "$d/stderr.txt"; then
  pass=$((pass + 1)); echo "[PASS] leak check (keyword+URL): 6 lines flagged, exempt TOKEN_TYPE not flagged, no value printed (exit $rc). Hook output:"
  sed 's/^/    stderr| /' "$d/stderr.txt"
else
  fail=$((fail + 1)); echo "[FAIL] leak check (keyword+URL): expected 6 flagged lines, got:"
  sed 's/^/    stderr| /' "$d/stderr.txt"
fi
rm -rf "$d"

# ---- round 3: code-expression values ---------------------------------------
run_case "code: SECRET_KEY = os.environ[\"X\"]"        ALLOW  a.py   'SECRET_KEY = os.environ["SECRET_KEY"]'
run_case "code: SECRET_KEY = os.getenv(\"X\")"         ALLOW  a.py   'SECRET_KEY = os.getenv("SECRET_KEY")'
run_case "code: API_KEY = settings.API_KEY"           ALLOW  a.py   'API_KEY = settings.API_KEY'
run_case "code: unquoted value with ( only"           ALLOW  a.py   'DB_PASSWORD = getpass()'
run_case "code: unquoted value with [ only"           ALLOW  a.py   'DB_PASSWORD = secrets[0]'
run_case "code: TOKEN=\$(cat file)"                   ALLOW  a.sh   'TOKEN=$(cat /run/secrets/token)'
run_case "code: TOKEN=\`gh auth token\`"              ALLOW  a.sh   'TOKEN=`gh auth token`'
run_case "code: quoted \${X:-default} starts with \${" ALLOW a.sh   'DB_PASSWORD="${DB_PASSWORD_FILE:-x}"'
run_case "code: value starting with \$("              ALLOW  a.sh   'DB_PASSWORD="$(cat /run/secrets/pw)"'
run_case "code: quoted literal WITH a dot is still a literal" BLOCK a.txt 'DB_PASSWORD="abc.123fake"'
run_case "code: unquoted literal without ( [ . still blocked" BLOCK a.txt 'DB_PASSWORD=abc123fake'
run_case "code: regex const PASSWORD_REGEX = /^.{8,}\$/" ALLOW a.ts  'const PASSWORD_REGEX = /^.{8,}$/;'

# ---- round 3: TOKEN as a whole word; _TOKENS _URL _REGION suffixes ------------
run_case "word: MAX_TOKENS=4096"                      ALLOW  a.cfg  'MAX_TOKENS=4096'
run_case "word: TOKENIZER=gpt2"                       ALLOW  a.cfg  'TOKENIZER=gpt2'
run_case "word: TOKENS_PER_MINUTE=1000"               ALLOW  a.cfg  'TOKENS_PER_MINUTE=1000'
run_case "word: MYTOKEN=abc is not a whole word"      ALLOW  a.cfg  'MYTOKEN=abc123fake'
run_case "word: TOKEN=abc (bare word) blocked"        BLOCK  a.cfg  'TOKEN=abc123fake'
run_case "word: TOKEN_ABC=abc (leading word) blocked" BLOCK  a.cfg  'TOKEN_ABC=abc123fake'
run_case "word: SLACK_BOT_TOKEN=abc still blocked"    BLOCK  a.cfg  'SLACK_BOT_TOKEN=abc123fake'
run_case "word: other keywords still match inside"    BLOCK  a.cfg  'XPASSWORDX=abc123fake'
run_case "suffix _URL: PASSWORD_RESET_URL=https://x"  ALLOW  a.cfg  'PASSWORD_RESET_URL=https://app.example.com/reset'
run_case "suffix _URL: OAUTH_TOKEN_URL=https://x"     ALLOW  a.cfg  'OAUTH_TOKEN_URL=https://example.com/oauth/token'
run_case "suffix _REGION: SECRET_MANAGER_REGION"      ALLOW  a.cfg  'SECRET_MANAGER_REGION=us-east-1'
run_case "suffix kept: PASSWORD_MIN_LENGTH=12"        ALLOW  a.cfg  'PASSWORD_MIN_LENGTH=12'
run_case "suffix kept: CSRF_TOKEN_HEADER"             ALLOW  a.cfg  'CSRF_TOKEN_HEADER=X-CSRF-Token'
run_case "suffix kept: TOKEN_TYPE=bearer"             ALLOW  a.cfg  'TOKEN_TYPE=bearer'
run_case "suffix not a prefix: URL_TOKEN=abc blocked" BLOCK  a.cfg  'URL_TOKEN=abc123fake'
run_case "suffix not a prefix: REGION_SECRET=abc"     BLOCK  a.cfg  'REGION_SECRET=abc123fake'
run_case "camelCase suffix: secretName: \"x\" allowed" ALLOW a.yml  'secretName: "my-secret"'
run_case "known limit: TOKEN_KEY = \"auth_token\" blocked" BLOCK a.ts 'const TOKEN_KEY = "auth_token";'
run_case "known limit: USE_CREDENTIALS=true blocked"  BLOCK  a.cfg  'USE_CREDENTIALS=true'
run_case "known limit: JWT_ACCESS_TOKEN_EXPIRES=3600 blocked" BLOCK a.cfg 'JWT_ACCESS_TOKEN_EXPIRES=3600'

# ---- round 3: dev hosts for credentialed URLs -------------------------------
run_case "dev host localhost"                         ALLOW  a.cfg  'DB=postgres://postgres:postgres@localhost:5432/dev'
run_case "dev host 127.0.0.1"                         ALLOW  a.cfg  'DB=mysql://root:rootpw@127.0.0.1:3306/dev'
run_case "dev host [::1]"                             ALLOW  a.cfg  'DB=postgres://u:abc123fake@[::1]:5432/dev'
run_case "dev host host.docker.internal"              ALLOW  a.cfg  'DB=postgres://u:abc123fake@host.docker.internal/dev'
run_case "dev host LOCALHOST (case)"                  ALLOW  a.cfg  'DB=redis://:abc123fake@LOCALHOST:6379'
run_case "non-dev host db:5432"                       BLOCK  a.yml  'url: postgres://app:abc123fake@db:5432/app'
run_case "non-dev host localhost.evil.example"        BLOCK  a.cfg  'DB=postgres://u:abc123fake@localhost.evil.example/db'
run_case "non-dev host 127.0.0.10"                    BLOCK  a.cfg  'DB=postgres://u:abc123fake@127.0.0.10/db'
run_case "non-dev host prod.example.com"              BLOCK  a.cfg  'DB=mongodb+srv://u:abc123fake@prod.example.com/db'
run_case "dev host then real host on same line"       BLOCK  a.cfg  'a=redis://:x1y2z3@localhost b=redis://:abc123fake@cache.example.com'

# ---- round 3: lowercase / mixed-case names, QUOTED literals only --------------
run_case "lc: password = \"x\""                       BLOCK  a.py   'password = "abc123fake"'
run_case "lc: api_key = 'x'"                          BLOCK  a.py   "api_key = 'abc123fake'"
run_case "lc: JSON \"api_key\": \"x\""                BLOCK  a.json '{"api_key": "abc123fake"}'
run_case "lc: JSON \"password\": \"x\""               BLOCK  a.json '{"password": "abc123fake"}'
run_case "lc: client_secret: 'x'"                     BLOCK  a.yml  "client_secret: 'abc123fake'"
run_case "lc: jwt_secret_key = \"x\""                 BLOCK  a.py   'jwt_secret_key = "abc123fake"'
run_case "lc: aws_secret_access_key = \"x\""          BLOCK  a.cfg  'aws_secret_access_key = "abc123fake"'
run_case "mixed: Db_Password = \"x\""                 BLOCK  a.py   'Db_Password = "abc123fake"'
run_case "camel: clientSecret: \"x\""                 BLOCK  a.ts   'clientSecret: "abc123fake"'
run_case "camel: accessToken = \"x\""                 BLOCK  a.ts   'const accessToken = "abc123fake";'
run_case "lc unquoted: password = abc"                ALLOW  a.py   'password = abc123fake'
run_case "lc unquoted: client_secret: abc"            ALLOW  a.yml  'client_secret: abc123fake'
run_case "lc unquoted: api_key = request.args"        ALLOW  a.py   'api_key = request.args["k"]'
run_case "lc empty: password = \"\""                  ALLOW  a.py   'password = ""'
run_case "lc ref: password = \"\$PW\""                ALLOW  a.sh   'password="$PW"'
run_case "lc placeholder: password = \"changeme\""    ALLOW  a.py   'password = "changeme"'
run_case "lc placeholder: \"token\": \"<token>\""     ALLOW  a.json '{"token": "<token>"}'
run_case "lc GH actions: token: \${{ secrets.X }}"    ALLOW  a.yml  'token: ${{ secrets.GITHUB_TOKEN }}'
run_case "lc exempt suffix: password_field = \"pw\""  ALLOW  a.py   'password_field = "pw"'
run_case "lc exempt suffix: token_type = \"bearer\""  ALLOW  a.py   'token_type = "bearer"'
run_case "lc exempt suffix: secret_name: \"x\""       ALLOW  a.yml  'secret_name: "x"'
run_case "lc non-secret name: username = \"x\""       ALLOW  a.py   'username = "abc123fake"'
run_case "lc non-secret name: <input type=\"password\">" ALLOW a.html '<input type="password" name="pw">'
run_case "lc in template stays template rule"         BLOCK  .env.example 'password=abc123fake'

# leak check: lowercase, URL and code classes together, one hit per line
d=$(new_repo)
cat > "$d/config.r3" <<'EOF'
password = "zq9leakcanary"
{"api_key": "zq9leakcanary"}
client_secret: 'zq9leakcanary'
u = "postgres://u:zq9leakcanary@db.example.com/x"
SECRET_KEY = os.environ["zq9leakcanary"]
DB=postgres://u:zq9leakcanary@localhost/x
password = zq9leakcanary
EOF
git -C "$d" add -- config.r3
git -C "$d" commit -q -m leak-check-r3 >"$d/stdout.txt" 2>"$d/stderr.txt"
rc=$?
if [ "$rc" -eq 0 ]; then
  fail=$((fail + 1)); echo "[FAIL] leak check (round 3): file was not blocked"
elif grep -q 'zq9leakcanary' "$d/stderr.txt" "$d/stdout.txt"; then
  fail=$((fail + 1)); echo "[FAIL] leak check (round 3): secret value printed by hook"
elif [ "$(grep -c '^  config.r3:[0-9]* (' "$d/stderr.txt")" -eq 4 ]; then
  pass=$((pass + 1)); echo "[PASS] leak check (round 3): 4 lines flagged, code/dev-host/unquoted-lowercase lines not flagged, no value printed (exit $rc). Hook output:"
  sed 's/^/    stderr| /' "$d/stderr.txt"
else
  fail=$((fail + 1)); echo "[FAIL] leak check (round 3): expected 4 flagged lines, got:"
  sed 's/^/    stderr| /' "$d/stderr.txt"
fi
rm -rf "$d"

# ---- round 4: inline marker and .secret-guard-allow --------------------------
# run_allow NAME EXPECT ALLOW_CONTENT ALLOW_MODE RELPATH CONTENT [MUST_CONTAIN [MUST_NOT_CONTAIN]]
#   ALLOW_CONTENT: text for .secret-guard-allow at the repo root, or "-" for none
#   ALLOW_MODE: untracked (working tree only), staged (staged with the target),
#               tracked (committed first, then only the target is staged)
#   RELPATH is force-added. Output is checked for canary leaks like run_case.
run_allow() {
  local name="$1" expect="$2" allow="$3" amode="$4" rel="$5" content="$6" must="${7:-}" mustnot="${8:-}"
  local d err rc got v leaked=0 ok=1
  d=$(new_repo)
  if [ "$allow" != "-" ]; then printf '%s\n' "$allow" > "$d/.secret-guard-allow"; fi
  if [ "$allow" != "-" ] && [ "$amode" = tracked ]; then
    git -C "$d" add -f -- .secret-guard-allow
    git -C "$d" commit -q -m allow >"$d/stdout0.txt" 2>"$d/stderr0.txt" || { echo "[FAIL] $name: setup commit of allow file failed"; sed 's/^/    stderr| /' "$d/stderr0.txt"; fail=$((fail + 1)); rm -rf "$d"; return; }
  fi
  mkdir -p "$d/$(dirname "$rel")"
  printf '%s\n' "$content" > "$d/$rel"
  git -C "$d" add -f -- "$rel"
  if [ "$allow" != "-" ] && [ "$amode" = staged ]; then git -C "$d" add -f -- .secret-guard-allow; fi
  err="$d/stderr.txt"
  git -C "$d" commit -q -m "test $name" >"$d/stdout.txt" 2>"$err"
  rc=$?
  if [ "$rc" -eq 0 ]; then got=ALLOW; else got=BLOCK; fi
  for v in $CANARY_VALUES; do
    if grep -q "$v" "$err" "$d/stdout.txt"; then leaked=1; fi
  done
  if [ -n "$must" ] && ! grep -q -- "$must" "$err"; then ok=0; fi
  if [ -n "$mustnot" ] && grep -q -- "$mustnot" "$err"; then ok=0; fi
  if [ "$got" = "$expect" ] && [ "$leaked" -eq 0 ] && [ "$ok" -eq 1 ]; then
    pass=$((pass + 1)); status=PASS
  else
    fail=$((fail + 1)); status=FAIL
  fi
  if [ "$leaked" -eq 1 ]; then status="FAIL(value leaked)"; fi
  if [ "$ok" -eq 0 ]; then status="$status(output check '$must'/'$mustnot')"; fi
  echo "[$status] $name: expected $expect, got $got (exit $rc)"
  if [ -s "$err" ]; then sed 's/^/    stderr| /' "$err"; fi
  rm -rf "$d"
}

# inline marker (E1)
run_case "marker: # secret-guard: allow on the line"   ALLOW  a.py   'JWT_SECRET_KEY = "abc123fake"  # secret-guard: allow'
run_case "marker: // secret-guard: allow on the line"  ALLOW  a.js   'const x = {"api_key": "abc123fake"}; // secret-guard: allow (fixture)'
run_case "marker: unquoted NAME=value + marker"        ALLOW  a.sh   'BUFFER_API_KEY=abc123fake # secret-guard: allow'
run_case "marker: lowercase quoted + marker"           ALLOW  a.py   'password = "abc123fake"  # secret-guard: allow'
run_case "marker: URL credentials + marker"            ALLOW  a.py   'u = "postgres://u:abc123fake@db.example.com/x"  # secret-guard: allow'
run_case "marker on PREVIOUS line does nothing"        BLOCK  a.py   '# secret-guard: allow
JWT_SECRET_KEY = "abc123fake"'
run_case "marker on the NEXT line does nothing"        BLOCK  a.py   'JWT_SECRET_KEY = "abc123fake"
# secret-guard: allow'
run_case "marker covers only its own line"             BLOCK  a.py   'A_TOKEN = "abc123fake"  # secret-guard: allow
B_TOKEN = "abc123fake"'
run_case "marker does not rescue a staged .env"        BLOCK  .env   'X=1 # secret-guard: allow' force
run_case "marker does not rescue a staged *.env"       BLOCK  prod.env 'X=1 # secret-guard: allow'
run_case "marker does not rescue a template value"     BLOCK  .env.example 'A=abc123fake # secret-guard: allow'
run_case "marker does not rescue template placeholder" BLOCK  .env.sample  'A=changeme # secret-guard: allow'
run_case "marker text without a secret is harmless"    ALLOW  a.py   '# secret-guard: allow'
run_case "marker with different spelling does nothing" BLOCK  a.py   'JWT_SECRET_KEY = "abc123fake"  # secret-guard:allow'

# path allowlist (E2)
run_allow "allow: tests/** covers tests/test_a.py"     ALLOW 'tests/**' untracked tests/test_a.py 'JWT_SECRET_KEY = "abc123fake"'
run_allow "allow: tests/** covers nested tests/x/y.py" ALLOW 'tests/**' untracked tests/x/y.py 'DB=postgres://u:abc123fake@db.example.com/x'
run_allow "allow: tracked allow file, no NOTICE"       ALLOW 'tests/**' tracked tests/test_a.py 'JWT_SECRET_KEY = "abc123fake"' "" NOTICE
run_allow "allow: exact path glob (test_ basename)"    ALLOW $'# fixtures\n\nscripts/git-hooks/test_pre_commit.sh   ' untracked scripts/git-hooks/test_pre_commit.sh 'JWT_SECRET_KEY = "abc123fake"'
run_allow "allow: **/test_* glob"                      ALLOW '**/test_*' untracked pkg/sub/test_keys.py 'JWT_SECRET_KEY = "abc123fake"'
run_allow "allow: *_test.* glob"                       ALLOW '*_test.*' untracked keys_test.go 'JWT_SECRET_KEY = "abc123fake"'
run_allow "allow: **/tests/** nested test dir"         ALLOW '**/tests/**' untracked backend/tests/test_k.py 'JWT_SECRET_KEY = "abc123fake"'
run_allow "allow: path outside the glob is NOT covered (tests/** vs src/)" BLOCK 'tests/**' untracked src/app.py 'JWT_SECRET_KEY = "abc123fake"'
run_allow "allow: real-looking key in a non-test file" BLOCK 'tests/**' untracked config/prod.py 'STRIPE_API_KEY="zq9leakcanary"'
run_allow "allow: tests/** does not cover testsuite/" BLOCK 'tests/**' untracked testsuite/a.py 'JWT_SECRET_KEY = "abc123fake"'
run_allow "allow: * in a glob does not cross /"        BLOCK 'tests/*.py' untracked tests/sub/a.py 'JWT_SECRET_KEY = "abc123fake"'
run_allow "allow: does not rescue tests/.env"          BLOCK 'tests/**' untracked tests/.env 'X=1'
run_allow "allow: does not rescue tests/a.env"         BLOCK 'tests/**' untracked tests/a.env 'X=1'
run_allow "allow: does not rescue template value in tests/" BLOCK 'tests/**' untracked tests/prod.env.example 'A=abc123fake'
run_allow "allow: template empty value in tests/ still ok" ALLOW 'tests/**' untracked tests/prod.env.example 'A='
run_allow "allow: no allow file, tests/ file blocked"  BLOCK '-' untracked tests/test_a.py 'JWT_SECRET_KEY = "abc123fake"'
# NOTICE
run_allow "NOTICE when .secret-guard-allow is staged"  ALLOW 'tests/**' staged tests/test_a.py 'JWT_SECRET_KEY = "abc123fake"' 'NOTICE: .secret-guard-allow'
run_allow "NOTICE does not appear when allow file untracked/unstaged" ALLOW 'tests/**' untracked tests/test_a.py 'x = 1' "" NOTICE
# rejected globs: the commit FAILS even though the staged file is clean
for g in '*' '**' '**/*' '/etc/tests/**' '/tests/**' '../tests/**' 'tests/../src/**' 'src/**' 'docs/*.md' 'tests/**
src/**' 'test_*/x' 'testing/**' '?est/**'; do
  run_allow "reject glob: $(printf '%s' "$g" | tr '\n' ' ')" BLOCK "$g" untracked README.md 'hello' 'rejected'
done
run_allow "reject glob in STAGED allow file also fails" BLOCK '*' staged README.md 'hello' 'rejected'
# leak check: allow file present, real-looking key outside it, value never printed
run_allow "leak: allowlist present, non-test key blocked, no value printed" BLOCK 'tests/**' untracked app/config.py 'JWT_SECRET_KEY = "zq9leakcanary"' 'app/config.py:1 (JWT_SECRET_KEY)'
run_allow "leak: rejected-glob error never prints values" BLOCK '*' untracked app/config.py 'JWT_SECRET_KEY = "zq9leakcanary"' 'rejected'

# ---- chain: the original user.email policy still applies --------------------
d=$(new_repo)
git -C "$d" config user.email someone@example.com
printf 'hello\n' > "$d/README.md"
git -C "$d" add -- README.md
git -C "$d" commit -q -m email-check >"$d/stdout.txt" 2>"$d/stderr.txt"
rc=$?
if [ "$rc" -ne 0 ] && grep -q "must be chad@tindel.net" "$d/stderr.txt"; then
  pass=$((pass + 1)); echo "[PASS] original user.email check still blocks (exit $rc)"
else
  fail=$((fail + 1)); echo "[FAIL] original user.email check did not block (exit $rc)"
fi
rm -rf "$d"

echo "RESULT ($(bash -c 'echo "$BASH_VERSION"')): $pass passed, $fail failed"
[ "$fail" -eq 0 ]
