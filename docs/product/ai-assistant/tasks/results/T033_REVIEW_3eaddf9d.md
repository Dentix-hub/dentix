<!-- CLASSIFICATION: ACTIVE -->
# Codex review of T033

**ACCEPTED locally** at `3eaddf9d35b85c1d692cc8ee6dfccffdae08108d` on A06. The execution base was `bbf1cc1830a2d388d790546e41be9f20d28296e2` and the planning base was `54173acaaedb0c0973217c2b2ace18f55218b677`.

- A confirmed save must match the draft and execution receipt. Patient, appointment or next-visit, finance and clinical query families use the production key prefixes. An active observer proves the affected appointment view refetches while an unrelated patient view stays fresh. Direct cache tests cover string and numeric patient IDs, a mismatched receipt, other owners and unsaved outcomes.
- Review added a fresh TanStack Query client on user, clinic, role or logout changes. The session boundary remounts cached routes, and a completion against a previous client cannot repopulate the new session. Clinical invalidation takes the same owner predicate as the other families.
- The review corrected capacity handling for HTTP 200 typed turns and HTTP error payloads. An HTTP status alone supplies no claim about the provider or quota. The tests confirm separate capacity, daily quota and uncertain results without rendering synthetic names or amounts from error bodies.
- Arabic and English DOM tests verify dialog labels, live messages, RTL/LTR, the compact viewport classes, Tab, Escape and focus restoration. The assistant stays a dock alongside the clinical page. Real-device viewport and assistive-technology checks remain part of T040.

| Independent gate | Result |
|---|---|
| Targeted Vitest suites covering AI, cache, i18n, auth, patient workspace, appointments and connectivity | 159 passed across 19 files, exit 0 |
| ESLint on changed JS/JSX, design guardrails against A06 base, and Git whitespace | exit 0 |
| Production Vite build | exit 0 |

Commands and outputs are in `/home/ubuntu/dentix-task-artifacts/ai-assistant-plan-queue/T033/codex-final-commands.sh`, `/home/ubuntu/dentix-task-artifacts/ai-assistant-plan-queue/T033/codex-acceptance.log` and `/home/ubuntu/dentix-task-artifacts/ai-assistant-plan-queue/T033/codex-build.log`. The build ran `node_modules/.bin/vite build --outDir /home/ubuntu/dentix-task-artifacts/ai-assistant-plan-queue/T033/codex-vite-build --emptyOutDir`. The reviewed code is frontend only and the verification used synthetic data. The local delivery bundle is `/home/ubuntu/dentix-t033-a06-cache-accessibility-accepted.bundle`.

T034 still requires accepted local ASR quality and privacy evidence. T036 is separately eligible under the dependency ledger.
