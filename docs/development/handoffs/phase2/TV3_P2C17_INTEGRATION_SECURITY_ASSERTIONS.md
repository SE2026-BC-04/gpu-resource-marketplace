# TV3-P2C-17: integration security assertions

**Updated at main `05f342f15a6e919ee664bb2dea74336548a5b9f6` for TV3-P2C-17.** These are the security properties TV3 needs shown when the ports are integrated. They define no new contract; where a source is `PROPOSED_FOR_ACK` or `PENDING_PARAMS`, the assertion has the same standing. **Every row is `NOT_RUN`** at integration level. An existing isolated test is reusable material, not a pass.

Test files are in `backend/tests/`: W `test_signed_v1_wire.py`, V `test_signed_v1_verifier.py`, N `test_signed_v1_negative_suite.py`, K `test_signed_v1_key_lifecycle.py`, P `test_signed_v1_receipt_contract.py`, S `test_trusted_snapshot_v1.py`, T `test_callback_service_token.py`, R `test_callback_route_handler.py`, C `test_callback_ingest_contract.py`, F `fixtures_p2c16.py`.

## TV2: provider and database

| ID | Assertion | Oracle | Reuse | Precondition / gate | Status |
|---|---|---|---|---|---|
| SA-01 | 202 only after a durable commit | a row is readable from a new session for every 202 | C::test_every_port_result_has_one_http_answer; F `success_case` | R2, UoW, ingest provider | NOT_RUN |
| SA-02 | An unresolved unknown `COMMIT` is never 202. Only after the approved reconciliation on fresh state confirms a durable `Stored`/`ExactDuplicate` is 202 allowed; no blind reinsert | (a) unresolved: 503; (b) reconciled durable result: 202 with exactly one row and no second insert | C::test_unknown_commit_is_503_and_the_retry_of_the_same_bytes_is_duplicate (covers 503 then retry with a double) | UoW (#113), ingest provider | NOT_RUN |
| SA-03 | Original bytes, `envelope_sha256` and `received_at` are kept and never overwritten | byte equality after duplicate and collision, both commit orders | C::test_same_result_id_with_other_bytes_is_a_collision_and_overwrites_nothing; F `same_result_id_reencoded_pair` | ingest provider | NOT_RUN |
| SA-04 | Replay and collision are decided by digest and trusted binding, without general raw `SELECT` for the API role | `DUPLICATE`/409 as specified; raw read denied | F `same_result_id_conflicting_pair` | R2 grants (#112), D-01 | NOT_RUN |
| SA-05 | Late or unbound callbacks leave no row; equality with the deadline is late | -1 us stored, deadline and +1 us not | F `deadline_instants` | ingest provider | NOT_RUN |
| SA-06 | The verification key is looked up by `key_id`, not filtered by Worker; only a definitive no-row answer is `KEY_ABSENT` | other Worker's row gives `KEY_WORKER_MISMATCH`; outage gives no verdict | K::test_the_lookup_uses_the_signed_key_id_and_asks_once; S::test_signed_key_id_registered_to_another_worker_is_key_worker_mismatch | trusted-read provider | NOT_RUN |
| SA-07 | The snapshot is coherent, read-only and closed before verification; drift fails closed | no open transaction during verify; concurrent change gives no verdict | S::test_port_read_failure_never_calls_the_verifier | trusted-read provider | NOT_RUN |
| SA-08 | Provider errors crossing the boundary carry no DSN, SQL, bytes or key | log and traceback scan under injected faults | C::test_no_port_fault_is_202_or_leaves_its_text_in_logs; S::test_unavailable_error_is_sanitized | both providers | NOT_RUN |
| SA-09 | Two separate properties: (a) the Simulator has no SQL identity; (b) the native API and Manager roles are refused `SELECT` on `simulation_references`. The approved insert-only oracle role of the API is unchanged | (a) no database credential or connection in the Simulator; (b) permission denied for `SELECT` with the real logins | none in TV3 files | R2 grants | NOT_RUN |

## TV1: Manager, finalization and composition

| ID | Assertion | Oracle | Reuse | Precondition / gate | Status |
|---|---|---|---|---|---|
| SA-10 | **Gate A:** under lock, every persisted or scored field (`outcome`, `failure_reason`, `result_digest`, `finished_at_wire`) is checked or re-derived from the retained original bytes | a modified carrier writes nothing | P::test_replace_keeps_the_issuer_so_consumer_must_recheck_under_locks_b_if_07 | Gate A closed with TV3/TV5 | NOT_RUN |
| SA-11 | A verifier fault never becomes a rejection or `SYSTEM_FAULT`; the row stays `PENDING` | each of the four fault classes: no `reject_candidate`, no finalize | V::test_every_non_definitive_fault_shares_one_root_and_is_not_a_type_error | Manager adapter | NOT_RUN |
| SA-12 | A fault blocks only its Job; other Jobs and supervisor groups continue, and the category is reported without secrets | second Job verified in the next cycle | F `invalid_then_valid_sequence` | #65 F1/F2 fixed | NOT_RUN |
| SA-13 | Only the four definitive codes reject; an invalid row never hides a later valid one | first valid on-time candidate finalizes once | F `invalid_then_valid_sequence` | candidate ports | NOT_RUN |
| SA-14 | After restart or unknown settlement no cached verdict is reused and no unresolved item is written blindly | reload and re-verify; fence holds across restart | F `success_case` | **Gate B** | NOT_RUN |
| SA-15 | The callback route is on the existing API listener, internal only: no frontend or public proxy route, not in the public schema, no new listener | probe through the composed deployment | R::test_only_one_post_route_and_it_is_not_in_the_public_schema; R::test_app_factory_does_not_mount_the_callback_route (to be replaced at mount) | mount decision, ingress review | NOT_RUN |
| SA-16 | Authentication happens before the body is read; the approved size and depth limits apply in the composed app and equal those used by verification | over-limit gives 422 with no row | R::test_no_body_message_is_read_before_authentication_succeeds; R::test_chunked_body_is_bounded_while_it_is_received | `PENDING_PARAMS` closed | NOT_RUN |
| SA-17 | Callback token differs in value from the dispatch token and the user JWT secret, and each wrong one gets 401 | composed-configuration check plus the direction matrix | T::test_distinct_provisioning_refuses_the_other_direction_token; `service_token_fixtures.py` | provisioning (with TV5) | NOT_RUN |
| SA-18 | No secret, envelope or signature in logs, errors or `repr`, including settings validation errors and fault chains | marker scan of all service logs and error bodies | R::test_failures_never_expose_what_was_sent; T::test_logs_never_contain_token_or_header; N::test_every_wire_error_traceback_is_free_of_input | SF-1, SF-2 dispositions | NOT_RUN |

## TV5: Simulator and Compose

| ID | Assertion | Oracle | Reuse | Precondition / gate | Status |
|---|---|---|---|---|---|
| SA-19 | Signer and backend verifier agree on the exact bytes | cross-runtime vectors verify; any changed byte fails | V::test_adr004_vector_is_verified_with_every_field_populated; `simulator/tests/test_signed_v1.py` | composition | NOT_RUN |
| SA-20 | Retries resend identical bytes and `result_id` | digest equal across attempts; one row | F `success_case` | sender composition (#73) | NOT_RUN |
| SA-21 | Compose provisions the callback token to API and Simulator only, from untracked secrets; behaviour follows [`DEC-P2C-CALLBACK-AUTH-01`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/117#issuecomment-7349701593): unset gives 503, a wrong credential 401, an empty or non-canonical value fails startup | inspect composed environment; startup and request checks for each case | T::test_unprovisioned_token_is_503_for_every_request; T::test_invalid_token_is_rejected_without_echoing_the_value | provisioning and mount | NOT_RUN |
| SA-22 | The private signer key stays in the Simulator: never in the database, images, repository or logs; reload after restart matches the registered public key | scan plus restart proof | K::test_a_k2_private_key_cannot_sign_in_the_name_of_k1 | provisioning, G1 | NOT_RUN |
| SA-23 | The Simulator's envelope bound is no looser than the backend's | oversize refused before send | W::test_drt19_body_of_exactly_16384_bytes_is_accepted_and_16385_is_rejected | SF-3, `PENDING_PARAMS` | NOT_RUN |

## TV4 with TV1/TV2: key rotation and allocation

| ID | Assertion | Oracle | Reuse | Precondition / gate | Status |
|---|---|---|---|---|---|
| SA-24 | No allocation for a Worker without current signer readiness, or during two-key quiesce; both lock orders | zero new attempt | none in TV3 files | G1, D-18, `D-IF-07` | NOT_RUN |
| SA-25 | A stored K1 receipt still verifies during quiesce and after K1 is retired; allocation state never rejects it | finalizes under normal rules | K::test_a_k1_receipt_verifies_from_k1_in_every_rotation_step | rotation transaction | NOT_RUN |
| SA-26 | Off-curve, non-canonical and small-order keys cannot become active | admission refuses every entry of the table, off-curve included | `key_fixtures_v1.py`; K::test_known_limitation_the_verifier_refuses_every_table_entry_except_off_curve | G1 admission | NOT_RUN |

**Counts by lead owner:** TV2 9, TV1 9, TV5 5, TV4 (with TV1/TV2) 3; total 26. Suspected key compromise (`C-IF-09`) has no assertion until the owner decides the policy.
