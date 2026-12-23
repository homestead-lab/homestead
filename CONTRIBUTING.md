# Contributing to Homestead

Thanks for helping. Homestead manages a whole cluster from inside it, so the bar
is careful rather than clever: a change should say what it does, check before it
acts, and leave a person able to see what happened.

## How the project is built

- **Server:** Python 3.12, standard library only at runtime, apart from the
  optional node-allocation collector, which uses gRPC and Protocol Buffers from
  hash-pinned wheels (`requirements-topology.txt`). No frameworks -
  `server/server.py` routes requests and each feature lives in its own
  `server/homestead_*.py` module. A new route goes in its module's `ROUTES`
  table with its role (`server/homestead_routes.py`), not a new branch in
  `server.py`; a test keeps `server.py` from growing. A new dependency needs a
  very good reason; the image is small and has nothing to patch.
- **Browser:** plain JavaScript and one stylesheet, no build step. Files in
  `web/js/` are loaded in order by `web/index.html` and share globals such as
  `api()`, `paint()`, `modal()` and `toast()`. The vendored libraries are the
  Monaco editor, noVNC, xterm.js and two fonts, all in `web/vendor/` and listed
  in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- **Manifests:** `deploy/deploy.yaml` is the source of truth for what Homestead
  installs and the permissions it holds. Homestead carries it in its image and
  updates its own ClusterRole to match on start, so a new permission reaches
  existing installs by an ordinary upgrade.

How the server talks to Kubernetes, chooses a leader and runs jobs is in
[docs/architecture.md](docs/architecture.md).

### Project layout

| Path | Holds |
|---|---|
| `server/` | `server.py` and one `homestead_*.py` module per feature |
| `web/` | `index.html`, the stylesheet, `web/js/` and the service worker `sw.js` |
| `web/js/demo*.js` | the sample cluster the demo answers from: `demo.js` (the shared fixtures, `?demo=1` and its fetch), one `demo-<area>.js` per API area, `demo-scenarios.js` last |
| `deploy/` | the manifests Homestead installs, some generated (see below) |
| `charts/` | the Helm chart, rendered by `scripts/render_chart.py` |
| `tests/` | `test_*.py` for the server, `*.test.js` for browser code |
| `tests/integration/` | longer browser flows and real-cluster rehearsals CI runs |
| `scripts/` | renderers, release helpers and the browser audits |
| `docs/` | user and design documentation; `docs/wiki/` feeds the wiki |

Keep to it: a feature's server code goes in its own module rather than a
larger neighbour, and its browser code in the `web/js/` file for that area.

`server/server.py` is the composition root: imports, constants, each module's
`bind()`, start-up, and a handler that answers only the routes that need the
connection itself (cookies, request headers, forwarding to a linked Homestead,
a WebSocket). Every other route is declared in its module's `ROUTES`, and code
moved out of `server.py` reaches what `server.py` still owns through
`bind_routes()` and `_late`, so a test that patches `server.kget` reaches it
too. A module route that needs the connection reads `request.conn` (headers
without the secret ones, Homestead's own cookies, who the guard found) and
answers with `Reply(..., headers=..., cookies=(Cookie(...),))`; both are
checked before anything is sent. Code that runs after every request registers
with `homestead_routes.after(fn)`: it gets no body, query, cookies or session,
and asks by name for any of `HOOK_FIELDS` it needs. Three tests in
`tests/test_module_routes.py` hold this, and each failure says what to do:

- **the ratchet:** `server.py` may not grow past `MAX_LINES`; when it shrinks
  by more than 20 lines, lower `MAX_LINES` to its new length in the same commit;
- **the inline-route list:** a `/api/` path answered in `server.py`'s handler
  must be in `INLINE_ROUTES` with the reason it needs the handler; a new route
  goes in its module's `ROUTES` instead;
- **the alias cap:** a name kept on `server` only because a test patches it
  there sits in the marked alias block, capped by `ALIASES`; point the test at
  the module instead of adding one.

## Running it locally

You need Python 3.12 and, for the browser tests only, Node.js 20 or later.

```bash
PORT=8124 WEBROOT=web DATA_DIR=/tmp/homestead python server/server.py
```

Open <http://localhost:8124/?demo=1>. The demo answers every API call from
deterministic sample data in `web/js/demo*.js`, so the whole UI works with no
cluster. Without `?demo=1`, Homestead needs a cluster to talk to: run it in
one, or give it a service-account token the way the Deployment does.

## Tests

Run all three before sending a change; CI runs the same, with the server tests
split across four jobs (`scripts/run_tests.py --shard K/4`). Two test modules
need packages the server itself does not (`yaml` for the deploy and netplan
tests, `grpc` for the allocation collector), so install both requirements files
once, as CI does.

```bash
python -m pip install --only-binary=:all: --require-hashes -r requirements-topology.txt
python -m pip install --only-binary=:all: --require-hashes -r requirements-test.txt
python -m unittest discover -s tests
for file in web/js/*.js web/sw.js; do node --check "$file"; done
node --test tests/*.test.js
```

While working, `python scripts/run_tests.py --changed` is quicker: it runs the
server tests that name a module or web file your branch changes (against
`origin/dev`, or the base you give it), plus every test that scans the whole
tree. It is a quick check, not a substitute for the full run.

When several test classes share setup, put the helpers on a base class
without `test_*` methods. Python runs inherited tests again in each subclass.
Inherit a suite deliberately when the same assertions need to run against
different inputs or implementations, and explain what changes.
Import other test modules by module name. A module-level alias for a
`TestCase` class makes Python discover its tests again in the importing file.

The four CI shares use the times in `tests/durations.json`. A time rounded
to zero counts as 0.01 seconds so quick files spread across jobs. New files
use an estimate based on file size. The two state checks run last on every
job and have no effect on the split.
When the shares drift apart (a file got much slower or faster, or many new
ones), refresh it with `python scripts/run_tests.py --record-durations`,
which runs every test file once in one process and rewrites the file. A file
that fails keeps its last recorded time, and a file that does not read is
ignored: the shares are then balanced by file size.

On Windows, run the full suite as `python -X utf8 -m unittest discover -s tests`:
sources are UTF-8, and Windows otherwise reads text in its own code page.
`run_tests.py` turns that mode on by itself.

Every text file is checked out with LF line endings on every platform
(`.gitattributes`); many tests read sources byte for byte. A clone made on
Windows before that rule, or with `core.autocrlf` set, still has CRLF files
until they are checked out again. With nothing uncommitted, run once:

```bash
git rm -r --cached --quiet . && git reset --hard
```

Tests talk to small fakes of the Kubernetes API rather than a cluster. A change
in behaviour comes with a test that says, in its name, what should happen -
`test_a_ready_node_is_not_removed_from_here` rather than `test_remove_2`. A
bug fix starts with a test that fails without it.

- **Server code** is tested in `tests/test_<module>.py`, next to the module's
  existing tests. Call the module directly; go through `server.py` only to test
  routing or roles.
- **Browser code** is tested in `tests/<area>.test.js`. These load the real
  file into a `vm` context, so a function needs no export to be tested.
  `tests/helpers/load-ui.js` loads the shared components for view tests.
- **New API calls** get an answer in the demo file for their area, so the page
  works in the demo and the browser checks can open it. The file goes by the
  path's first part after `/api/`:

  | File | Paths |
  |---|---|
  | `demo-hosts.js` | `node`, `nodes`, `cluster`, `os-updates`, `host-console`, `hardware`, `uptime`, `power-schedules`, `passthrough`, `quorum`, `platform`, `capacity`, `placement`, `recovery`, `updates`, `ups` |
  | `demo-storage.js` | `volumes`, `storage`, `storageclasses`, `lh`, `longhorn`, `disks`, `shares`, `snapshot-files`, `weekly-trim`, `restore-tests`, `restore-swap`, `files`, `homestead`, `self` |
  | `demo-apps.js` | `workloads`, `workload`, `container`, `statefulset`, `compose`, `deploy`, `preview`, `appstore`, `edit`, `image-updates`, `images`, `helm`, `logos`, `logo-fit`, `gitops`, `namespaces`, `resources`, `portal`, `schedules` |
  | `demo-vms.js` | `vm`, `vms`, `vm-disks` |
  | `demo-move.js` | `move`, `fleet`, `objectstore`, `import`, `imports`, `sources` |
  | `demo-network.js` | `network`, `ipam`, `firewall` |
  | `demo-settings.js` | `settings`, `auth`, `setup`, `agents`, `config`, `mqtt`, `addons` |
  | `demo-activity.js` | `operations`, `events`, `alerts`, `changes`, `timeline`, `logs`, `history`, `monitoring`, `flow`, `overview`, `onboard`, `diagnostics`, `expiry`, `audit`, `logalerts` |

  A sample several areas read (the hosts, the apps, the volumes) lives in
  `demo.js` and reaches the other files through `window.__homesteadDemo`,
  which a file reads at its top. `demo-scenarios.js` loads last and sets the
  `?demo-scenario=` on the answers the others made. A new file needs its own
  `<script>` tag next to theirs in `index.html`. Any file in `web/js` named
  `demo.js` or `demo-<area>.js` (lower-case letters and hyphens) is a demo
  file: the server leaves it out of a plain visit and the UI guards skip it,
  so nothing else may take a name of that shape.

Some tests guard the project's structure rather than a feature: routes are
declared once and `server.py` does not grow (`test_module_routes.py`), pages
and dialogs follow `docs/design.md` (`design-rules.test.js`), values in inline
handlers are escaped once (`handler-escaping.test.js`), a value put into a
page's HTML is escaped with `esc()` or comes from a helper whose name ends in
`Html`, and a number goes through `Number()` or `esc()` as well
(`template-values.test.js`), and nothing uses the browser's own `alert` or
`confirm` (`no-native-dialogs.test.js`). When one of these fails, change the
code to fit the rule. If the rule itself is wrong, change it in its own pull
request, saying why.

### Browser checks

CI also opens every page and dialog in Chromium, at a desktop and a phone
width, against the demo. They need Playwright:

```bash
npm install --no-save --no-package-lock playwright@1.64.1
npx playwright install chromium
PORT=4173 WEBROOT=web DATA_DIR=/tmp/homestead-demo-data python server/server.py &
sh scripts/ci_ui_checks.sh pages
```

`scripts/ci_ui_checks.sh` lists the groups (`dialogs-0` to `dialogs-2`,
`dialog-flows`, `pages` and the rest); run the ones your change touches.
Screenshots land in `release-assets/`, which is ignored by Git.

With the local demo running and Playwright installed, the installed-phone
checks run with `node scripts/check_mobile_pwa.mjs`. Set `HOMESTEAD_URL` to
the demo address and `HOMESTEAD_TEST_BROWSER=webkit` to check the iPhone
layout, Safari's installed-app signal, refresh guards and gesture fixtures.
Chromium additionally exercises trusted touch input. Windows WebKit omits
native overscroll CSS; that assertion remains enabled in Chromium, and every
engine checks the viewport bounds. Emulation does not replace an iPhone test.

## Generated files

Some files are produced by scripts; edit the source and re-run the script.
Where a test is named, it fails when the two disagree. Nothing checks the
icons: re-run their script and commit the PNGs with any change to it.

| Generated | From | Run | Test |
|---|---|---|---|
| `deploy/nodeprobe.yaml` | `server/homestead_probe.py`, `server/probe/` | `python scripts/render_nodeprobe.py` | `tests/test_node_probe_upgrade.py` |
| `deploy/rbac.yaml` | the RBAC objects in `deploy/deploy.yaml` | `python scripts/render_rbac.py` | `tests/test_self.py` |
| `charts/homestead/` | `deploy/deploy.yaml`, and the probe as for `deploy/nodeprobe.yaml` | `python scripts/render_chart.py` | `tests/test_chart.py` |
| `docs/api/openapi.json` | the endpoints in `server/homestead_api_v1.py`, the scopes in `server/homestead_api_keys.py` | `python scripts/build_api_docs.py` | `tests/test_api_v1.py` |
| `docs/route-roles.md` | the routes in each module's `ROUTES`, `server/homestead_route_policy.py`, `server/homestead_web_paths.py`, the API endpoints and MCP tools | `python scripts/render_route_roles.py` (`--check` only compares) | `tests/test_route_roles.py` |
| `web/icons/*.png` | the mark's geometry in the script | `python scripts/render_icons.py` | none |

## Style

- **Match the code around you** - its naming, its comment density, its idioms.
- **Comments explain why**, in full sentences: the constraint, the trade-off,
  what went wrong before. What the code does should be readable from the code.
- **UI text is plain and specific.** Say what will happen and what it costs -
  "Stops frigate on shed, backs up its volumes, restores them here" - not
  "Proceed with operation?". Anything that deletes or restarts shows its impact
  first, and deleting data asks for the name to be typed.
- **Pages work at phone width.** Check a changed page at 375px as well as on a
  desktop, and in the light theme as well as the dark one.
- **Pages and dialogs follow [docs/design.md](docs/design.md).** Build them
  from the shared components - `web/js/ui.js`, stacked tables, stat cards, the
  guide - rather than one-off markup: one callout at most, numbers as meters
  and tables, explanations collapsed, buttons last. Add a new dialog to
  `scripts/audit_dialogs.mjs` and a new page to `scripts/audit_pages.mjs`;
  CI runs both at desktop and phone widths.
- **Permissions stay narrow.** A new permission goes in `deploy/deploy.yaml`
  with a comment saying what uses it; limit it by `resourceNames` where Kubernetes
  allows.
- **API answers and route names follow the written convention.** A refusal is
  an error status with `{"error": "..."}` (409 for a state that forbids it now,
  400 for a request its sender can fix); an action answers 200 with
  `"ok": true`; work that continues as a job answers with `operation`.
  Collections are plural and one thing singular (`/api/nodes`, `/api/node/drain`);
  `delete` is for what a person made, `remove` for taking something out of a
  place. The detail and the places where today's code differs are in
  [docs/architecture.md](docs/architecture.md#api-answers-and-route-names). A
  module follows it when a change touches its routes; no route is renamed for it.

## Code quality

- **Finished changes.** A pull request does its job completely: the code,
  its tests, its demo data and any docs it changes. Leave unrelated clean-ups
  for a pull request of their own.
- **Check before acting.** Code that changes a cluster reads the current state
  first and refuses, with a reason, when it would harm a running workload or
  lose data. Say in the test which case it refuses.
- **Errors reach a person.** A failure shows what went wrong and what to do
  next, rather than a stack trace or a silent retry.
- **No dead code.** Remove what a change makes unused, including its tests,
  demo data and CSS.
- **No secrets, addresses or names** from your own cluster in code, tests,
  screenshots or commits. Use `192.0.2.x` addresses and `example.com`.

## Commits and pull requests

- Pull requests target `dev`. `main` only receives releases.
- One pull request per issue, with the tests passing and each commit signed
  off (see [Sign-off](#sign-off)). A large feature is still one pull request:
  split it into commits, one per part, and list the parts in the description
  so each can be reviewed in turn.
- Don't stack pull requests that depend on each other, or open the same
  change in two of them. A fix the feature needs goes in as one of its
  commits; a fix that stands alone, for another issue, gets a pull request
  of its own.
- A commit message's first line says what changed for a person using Homestead;
  the body says why, and anything a reviewer should look at closely.
- Link the issue it fixes with `Fixes #123` in the description.
- Screenshots help for anything visual, at desktop and phone width, in the
  light and dark themes.

## Releases

`main` is the prod channel. `dev` is the preview channel. Both branches run
the same CI, and publication waits for that commit's successful CI. Existing
installs default to prod; admins change a cluster's channel in **Settings →
Updates**. Changing channel does not install anything. The normal review and
update policy still apply, including when returning from dev to an older prod
version. Helpers and app images keep their own update policies.

Maintainers release stable versions from `main`:

```bash
python scripts/bump_version.py 2.8.80
git commit -am "..."
git tag v2.8.80 && git push origin main v2.8.80
```

The tag runs the tests and publishes a multi-architecture image to GHCR.

For a dev release, merge the desired changes into `dev`, then bump and commit
the preview version before tagging:

```bash
git switch dev
python scripts/bump_version.py 2.8.81-dev.1
git commit -am "Release Homestead 2.8.81-dev.1"
git tag v2.8.81-dev.1
git push origin dev v2.8.81-dev.1
```

Increase the numeric dev suffix for each preview of a planned stable version:
`-dev.1`, `-dev.2`, and so on. Tags are immutable. To promote the code, merge
`dev` into `main`, bump to the stable version without the suffix, commit and
tag the stable release. Merge `main` back into `dev` before starting the next
preview line. A release tag must match the version in source and its commit
must belong to the corresponding branch.

Every release publishes its exact image version and a versioned Helm chart.
Prod alone updates `latest`, `prod`, and the major/minor image aliases. Dev
alone updates the `dev` image alias; its GitHub release is a prerelease and
never GitHub Latest. Updates discover numbered tags and install by digest,
so mutable aliases cannot change an approved rollout or its rollback image.
The release cleanup keeps the newest five dev release pages independently of
prod retention, while retaining all Git tags and registry images.

## Security

Please report a vulnerability privately through
[GitHub security advisories](https://github.com/homestead-lab/homestead/security/advisories/new)
rather than in an issue.

## Licence

Homestead's original code is source-available under [Apache License 2.0 with
Commons Clause 1.0](LICENSE), and that is how everyone receives it, your
contributions included.

By intentionally submitting a contribution for inclusion, you license it to
the maintainer, and the maintainer's successors and assigns, under the plain
[Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0), without the
Commons Clause. You also agree that the maintainer may distribute your
contribution as part of Homestead under the project's licence, or under other
terms, including a different licence or a separate commercial licence. The
wider grant lets the project change its licence later without tracing every
contributor; it does not take anything away from you. You retain your
copyright, and you may use your own contribution however you like.

Contributions are voluntary and unpaid. Any sponsorship, donation or licence
fee the project receives goes to the maintainer and creates no obligation or
payment to contributors.

Do not submit work you lack the right to license this way, including work
subject to incompatible employer terms.

### Sign-off

Each commit carries a `Signed-off-by:` line to confirm the
[Developer Certificate of Origin](https://developercertificate.org/) and the
terms above. `git commit -s` adds it from your Git name and email:

```text
Signed-off-by: Your Name <you@example.com>
```

A pull request whose commits are not signed off is not merged. To sign off
commits you have already made, run `git rebase --signoff origin/dev` and force
push the branch.

Third-party code retains its own licence. Keep its notices and source-access
requirements intact and list it in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
Do not apply the Commons Clause to third-party files. In particular, changes
to MPL-covered noVNC files remain MPL-covered, and GPL code must not be copied
or linked into Homestead's restricted code. Independently executed tools and
services require a separate compatibility and distribution review.

See [docs/licensing.md](docs/licensing.md) for the scope and compatibility audit.
