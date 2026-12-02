# TV3-P2C-15: negative security matrix (isolated part)

**Updated at main 05f342f15a6e919ee664bb2dea74336548a5b9f6 for TV3-P2C-17.** Statuses and test links only; case meanings are unchanged. The 13 rows moved to `ADDED` for TV3-P2C-17 rest on in-process tests, several on a consumer mapping with a test double (notably `API-INT-05..07`, `API-INT-10`, `LEAK-04`): native evidence for each stays `PENDING / NOT_RUN`. Row counts are not acceptance of any case.

**Task:** TV3-P2C-15 under DEC-PHASE2-BATCH-CODE-01 / TV3. **Source baseline:** #72 head `57cd0ad8a4b354cc80cddb49037083222517afe6` (since merged), which contains #68. Re-checked against main `05f342f15a6e919ee664bb2dea74336548a5b9f6`.

**Scope:** pure parser and verifier only. Rows updated for TV3-P2C-17 cite in-process tests of the token guard and the unmounted handler. No composed route, database or runtime case is executed here. PENDING rows are `NOT_RUN`, never PASS. `COVERED` / `ADDED` means the named pure test exists; it is not end-to-end evidence for the whole design ID.

**Test files:** W = `backend/tests/test_signed_v1_wire.py`, V = `backend/tests/test_signed_v1_verifier.py`, N = `backend/tests/test_signed_v1_negative_suite.py` (new), S = `simulator/tests/test_signed_v1.py` (not run by this task), T = `backend/tests/test_callback_service_token.py`, R = `backend/tests/test_callback_route_handler.py`, C = `backend/tests/test_callback_ingest_contract.py`, K = `backend/tests/test_signed_v1_key_lifecycle.py`.

**Fixtures:** ADR-004 section 3.4 public vector (W, V); Ed25519 keys created in memory (V, N); size/depth are `PROPOSED_MAX_ENVELOPE_BYTES` / `PROPOSED_MAX_NESTING_DEPTH`, still `PENDING_PARAMS`.

**Status:** `COVERED` = test already at the baseline; `ADDED` = new test closes (part of) the case; `PENDING(task)` = needs that task's dependency; `OUT_OF_SCOPE` = not mandatory in the MVP. `JSON-*`, `IJSON-*`, `SIZE-*`, `FAULT-*`, `LEAK-*` and letter suffixes are local row labels, not new design IDs. One row may group several design IDs, so counts are matrix rows.

**Counts (85 rows):** COVERED 25, ADDED 30, PENDING 29 (P2C-10: 1, P2C-11: 4, P2C-14: 3, P2C-16: 21), OUT_OF_SCOPE 1.

| Case | Negative input and expected oracle | Test (file::name) | Status |
|---|---|---|---|
| `WIRE-01` | non-canonical identifier -> FIELD_VALUE | W::test_wire01_every_identifier_must_be_canonical_lowercase_uuidv4 | COVERED |
| `WIRE-02` | non-canonical timestamp -> FIELD_VALUE | W::test_wire02_finished_at_has_exactly_one_canonical_form | COVERED |
| `WIRE-03` | output-object digest agrees across two implementations (TV5 signer side; verifier does not hash outputs) | none in backend | PENDING(P2C-16) |
| `WIRE-04` | padded / alternative alphabet / wrong length signature -> FIELD_VALUE | W::test_wire04_signature_is_exactly_canonical_86_character_base64url | COVERED |
| `WIRE-04b` | every non-canonical final character (spare bits set) -> FIELD_VALUE | N::test_every_non_canonical_final_signature_character_is_refused | ADDED |
| `WIRE-05` | permuted keys same JCS; wrong prefix/version -> INVALID_SIGNATURE | W::test_pretty_printed_and_reordered_input_keeps_bytes_but_yields_the_same_jcs; V::test_wrong_signed_bytes_are_invalid_signature | COVERED |
| `WIRE-06a` | duplicate/extra/missing member, numeric primitive -> typed wire error | W::test_wire06_*; W::test_missing_outer_field_is_rejected; W::test_extra_outer_field_is_rejected_and_a_supplied_public_key_is_never_accepted | COVERED |
| `WIRE-06b` | duplicate member nested / in arrays / identical values -> DUPLICATE_MEMBER | N::test_duplicate_member_at_any_depth_even_with_identical_values | ADDED |
| `WIRE-06c` | payload not an object -> PAYLOAD_SHAPE | N::test_payload_that_is_not_the_eleven_member_object_is_payload_shape | ADDED |
| `WIRE-07a` | changed claimed finished_at with old signature -> INVALID_SIGNATURE | V::test_sig04_changing_any_signed_field_with_the_old_signature_is_invalid_signature | COVERED |
| `WIRE-07b` | worker timestamp never moves server retention/dispute boundaries | none | PENDING(P2C-16) |
| `JSON-01` | empty / non-object / trailing data -> MALFORMED_JSON or ENVELOPE_SHAPE | W::test_non_object_or_malformed_json_is_rejected | COVERED |
| `JSON-02` | comment, trailing comma, quotes, control char, bad escape, truncated -> MALFORMED_JSON | N::test_non_rfc8259_syntax_is_malformed_json | ADDED |
| `IJSON-01` | invalid UTF-8, BOM | W::test_invalid_utf8_and_bom_are_rejected | COVERED |
| `IJSON-02` | encoded surrogate, overlong, above U+10FFFF, UTF-16 -> NOT_UTF8 | N::test_ill_formed_utf8_is_not_utf8 | ADDED |
| `IJSON-03` | lone surrogate escape in every member value and in a member name | W::test_lone_surrogate_escape_is_rejected_without_a_unicode_error; N::test_lone_surrogate_escape_in_any_payload_value_is_field_value; N::test_lone_surrogate_member_name_is_payload_shape | ADDED |
| `IJSON-04` | NaN / Infinity -> NON_JSON_CONSTANT | W::test_non_json_constants_are_rejected_wherever_they_appear | COVERED |
| `IJSON-05` | out-of-range / overflow / underflow / -0.0 number in any member -> FIELD_VALUE | N::test_any_number_in_a_payload_member_is_field_value | ADDED |
| `SIZE-01` | 16,384/16,385 bytes, depth 4/5, hostile nesting (PROPOSED_*, PENDING_PARAMS) | W::test_drt19_*; W::test_deeply_nested_input_is_rejected_without_recursion_errors | COVERED |
| `SIZE-02` | oversized string member -> TOO_LARGE; lower depth on stored bytes -> ParserDriftError | N::test_an_oversized_string_member_is_refused_by_the_proposed_size_bound; N::test_a_depth_limit_below_the_stored_envelope_is_drift_not_a_verdict | ADDED |
| `ENUM-01..03` | accepted outcomes drive Job/reputation effects (positive, business side) | V::test_sig03_* (verification only) | PENDING(P2C-16) |
| `ENUM-04..06a` | bad outcome/reason combinations -> schema rejection | W::test_enum_04_06_outcome_reason_and_schema_version_are_exact | COVERED |
| `ENUM-04..06b` | same combinations with a genuine signature -> still rejected, ParserDriftError if stored | N::test_a_genuine_signature_never_rescues_a_payload_that_is_not_strict_v1 | ADDED |
| `ENUM-06c` | Manager timeout fallback gives SYSTEM_FAULT | none | PENDING(P2C-16) |
| `SIG-01` | reordered/pretty JSON -> same signed bytes | V::test_sig01_reordered_pretty_printed_envelope_still_verifies_with_its_own_sha | COVERED |
| `SIG-02` | two runtimes agree on the frozen vector | V::test_adr004_vector_is_verified_with_every_field_populated; S::test_adr004_exact_schema_canonical_bytes_and_public_vector; S::test_node_independent_jcs_and_ed25519_verification | COVERED |
| `SIG-03` | ephemeral key signs and verifies | V::test_sig03_* | COVERED |
| `SIG-04a` | each signed field altered, old signature -> INVALID_SIGNATURE | V::test_sig04_changing_any_signed_field_with_the_old_signature_is_invalid_signature | COVERED |
| `SIG-04b` | each of 512 signature bits flipped -> INVALID_SIGNATURE | N::test_flipping_any_single_signature_bit_is_invalid_signature | ADDED |
| `SIG-04c` | WORKER_FAULT swapped to JOB_FAULT after signing -> INVALID_SIGNATURE | N::test_swapping_the_failure_reason_after_signing_is_invalid_signature | ADDED |
| `SIG-05a` | other key / other Worker's key row | V::test_sig05_*; V::test_key_absent_is_unknown_key | COVERED |
| `SIG-05b` | impersonation: attacker key claiming the registered key_id -> INVALID_SIGNATURE | N::test_forged_key_claiming_the_registered_key_id_is_invalid_signature | ADDED |
| `SIG-05c` | unsafe public keys -> TrustedKeyError, never a verdict | V::test_p1_* | COVERED |
| `SIG-05d` | off-curve key refused at registration (G1; known verifier limitation) | V::test_p1_known_limitation_an_off_curve_key_cannot_be_told_from_a_bad_signature_by_the_backend (documents the limit) | PENDING(P2C-14) |
| `SIG-06` | wrong Job/Attempt/Worker/Listing -> CONTEXT_MISMATCH | V::test_sig06_each_context_mismatch_is_rejected_with_the_examined_rows_identity | COVERED |
| `SIG-07` | unsupported version / extra field, genuinely signed -> rejected | V::test_bytes_that_ingress_admitted_but_do_not_parse_are_parser_drift_not_a_rejection; N::test_a_genuine_signature_never_rescues_a_payload_that_is_not_strict_v1 | ADDED |
| `SIG-08a` | other bytes against the stored hash -> EvidenceIntegrityError before parsing | V::test_envelope_hash_mismatch_is_an_evidence_integrity_error; N::test_other_bytes_against_the_stored_hash_are_evidence_integrity_before_parsing | ADDED |
| `SIG-08b` | identical replay -> identical receipt; second claim with same result_id verifies purely | N::test_identical_replay_gives_an_identical_receipt; N::test_a_second_signed_claim_with_the_same_result_id_is_left_to_the_inbox | ADDED |
| `SIG-08c` | DUPLICATE vs 409 COLLISION, one business effect | partial: C::test_replay_is_duplicate_even_after_the_job_is_terminal_and_keeps_received_at; one business effect needs TV2 | PENDING(P2C-11) |
| `SIG-09` | retired K1 still verifies | V::test_sig09_a_retired_key_still_verifies | COVERED |
| `SIG-10` | signed but false claim vs protected oracle | none | PENDING(P2C-16) |
| `SIG-11` | future V2 evolution exercise (not mandatory in MVP) | none | OUT_OF_SCOPE |
| `SIG-12` | bad timestamp, number, NaN, duplicate key | W::test_wire02_*; W::test_wire06_*; W::test_non_json_constants_are_rejected_wherever_they_appear | COVERED |
| `FAULT-01` | hash/result_id/drift/key/primitive faults are exceptions, never rejections; four codes only | V::test_every_non_definitive_fault_shares_one_root_and_is_not_a_type_error; V::test_rejection_code_enum_has_exactly_the_four_definitive_values | COVERED |
| `P2C-ACC-01` | only the correct direction-scoped Bearer authorizes a route | T::test_matrix_accepts_only_the_correct_token; R::test_bad_credentials_are_401_and_never_reach_the_port (callback side); native PENDING / NOT_RUN | ADDED |
| `P2C-ACC-02` | strict parse and frozen vector; malformed/extra/duplicate refused (cross-runtime run is separate) | W::test_adr004_vector_parses_and_extracts_exact_signed_parts; W::test_wire06_* | COVERED |
| `P2C-ACC-03` | wrong context/key never finalized (pure verdict: SIG-05, SIG-06) | none end to end | PENDING(P2C-16) |
| `P2C-ACC-04..05` | duplicate/collision and deadline in PostgreSQL | none | PENDING(P2C-11) |
| `P2C-ACC-06..07,09` | retained K1, planned rotation, once-only finalization | none end to end | PENDING(P2C-16) |
| `P2C-ACC-08` | no key, token, reference or envelope leak across logs, API, config (error strings only: LEAK-01..03) | none end to end | PENDING(P2C-16) |
| `API-COM-02` | private response is no-store with no secret leakage on the callback route | R::test_stored_is_202_stored_with_the_claimed_result_id; R::test_failures_never_expose_what_was_sent (unmounted handler); native PENDING / NOT_RUN | ADDED |
| `LEAK-01` | wire and verifier error strings do not echo input | W::test_errors_never_echo_input; V::test_faults_never_echo_input_keys_or_signatures | COVERED |
| `LEAK-02` | every wire code and formatted traceback free of input; no seed/signature/payload/key in faults | N::test_every_wire_error_traceback_is_free_of_input; N::test_verification_fault_tracebacks_hold_no_private_key_signature_or_payload | ADDED |
| `LEAK-03` | receipt reprs hide signature and signed bytes | V::test_receipt_repr_never_shows_signature_or_jcs_bytes; N::test_rejected_receipt_repr_holds_no_signature_payload_claim_or_key | ADDED |
| `LEAK-04` | parsed envelope objects must never reach logs (finding F1) | R::test_failures_never_expose_what_was_sent (handler only; object repr unchanged); native PENDING / NOT_RUN | ADDED |
| `API-INT-01` | dispatch auth and exact simulation_input | none | PENDING(P2C-16) |
| `API-INT-02` | missing / wrong / opposite-direction service token -> 401, no write | T::test_matrix_accepts_only_the_correct_token; R::test_bad_credentials_are_401_and_never_reach_the_port; native PENDING / NOT_RUN | ADDED |
| `API-INT-03` | dispatch replay after ACK loss | none | PENDING(P2C-16) |
| `API-INT-04` | same attempt, modified request | none | PENDING(P2C-16) |
| `API-INT-05` | 202 STORED only after commit | R::test_uncertain_outcomes_are_never_202; C::test_unknown_commit_is_503_and_the_retry_of_the_same_bytes_is_duplicate (consumer mapping with a test double; provider NOT_RUN); native PENDING / NOT_RUN | ADDED |
| `API-INT-06` | exact resend -> 202 DUPLICATE | C::test_replay_is_duplicate_even_after_the_job_is_terminal_and_keeps_received_at (consumer mapping with a test double; provider NOT_RUN); native PENDING / NOT_RUN | ADDED |
| `API-INT-07` | same result_id, other digest/binding -> 409 | C::test_same_result_id_with_other_bytes_is_a_collision_and_overwrites_nothing (consumer mapping with a test double; provider NOT_RUN); native PENDING / NOT_RUN | ADDED |
| `API-INT-08` | malformed/extra envelope -> HTTP 422, no row (parser part covered above) | R::test_parse_failures_are_422_before_the_port (unmounted handler); native PENDING / NOT_RUN | ADDED |
| `API-INT-09` | on-time callback processed late | none | PENDING(P2C-16) |
| `API-INT-10` | at/after deadline -> 409 | C::test_not_running_or_late_is_not_acceptable (consumer mapping with a test double; provider NOT_RUN); native PENDING / NOT_RUN | ADDED |
| `API-INT-11` | bad signature -> 202 then REJECTED (verdict covered by SIG-04) | none at HTTP level | PENDING(P2C-16) |
| `API-INT-12` | Manager crash around finalize | none | PENDING(P2C-16) |
| `SEC-01..04,07` | QA scenarios with Job/reputation oracles (pure verdicts covered by SIG-*) | none end to end | PENDING(P2C-16) |
| `SEC-05..06` | replay / result_id collision effects | none | PENDING(P2C-16) |
| `SEC-08` | secret boundary across sources, responses, logs | none (error strings only: LEAK-01..03) | PENDING(P2C-16) |
| `SEC-09` | signed but false claim | none | PENDING(P2C-16) |
| `P2C-NET-01..03` | callback token, wrong direction, client-facing route exposure | partial: token and direction in T::test_matrix_accepts_only_the_correct_token; client-facing exposure needs a mounted route | PENDING(P2C-10) |
| `P2C-NET-04` | missing/malformed secret fails closed, no HTTP header/log leak | T::test_unprovisioned_token_is_503_for_every_request; T::test_settings_diagnostics_never_repeat_a_refused_secret; T::test_logs_never_contain_token_or_header (callback token); native PENDING / NOT_RUN | ADDED |
| `P2C-DRT-01` | Bearer direction matrix | T::test_matrix_accepts_only_the_correct_token; R::test_bad_credentials_are_401_and_never_reach_the_port (no port call; no database); native PENDING / NOT_RUN | ADDED |
| `P2C-DRT-02` | bad envelope -> 422, no PENDING row (parser part covered above) | R::test_parse_failures_are_422_before_the_port (no port call; no database); native PENDING / NOT_RUN | ADDED |
| `P2C-DRT-03,26` | frozen vector; verifier runs without DB/network | V::test_adr004_vector_is_verified_with_every_field_populated; V::test_importing_the_verifier_pulls_in_no_database_http_or_logging_module | COVERED |
| `P2C-DRT-04..06b` | duplicate / collision / unique constraints | none | PENDING(P2C-11) |
| `P2C-DRT-07..18` | PG, rotation, deadline, crash, isolation scenarios | none | PENDING(P2C-16) |
| `P2C-DRT-19` | HTTP body bound, chunked, wrong Content-Length (parser bound: SIZE-01) | R::test_proposed_limits_boundary; R::test_chunked_body_is_bounded_while_it_is_received; R::test_declared_length_that_is_not_the_body_length_is_refused (PENDING_PARAMS); native PENDING / NOT_RUN | ADDED |
| `P2C-DRT-20,23..25` | stale verdict, oracle isolation, restart, retry escalation | none | PENDING(P2C-16) |
| `P2C-DRT-21` | drift on admitted row stays PENDING (fault half covered) | V::test_bytes_that_ingress_admitted_but_do_not_parse_are_parser_drift_not_a_rejection | PENDING(P2C-16) |
| `P2C-DRT-22` | housekeeping code refused in RejectedV1Receipt | V::test_a_rejected_receipt_cannot_carry_a_code_outside_the_enum | COVERED |
| `P2C-REPLAY-01..10` | ingress replay matrix | none | PENDING(P2C-11) |
| `P2C-KEY-01..11` | registry, rotation, compromise, unreadable registry | partial: SIG-05a, SIG-09; K::test_a_k1_receipt_verifies_from_k1_in_every_rotation_step; registry and rotation NOT_RUN | PENDING(P2C-14) |
| `P2C-SIGN-01..10` | G1 signer proof endpoint | none | PENDING(P2C-14) |

## Findings (source deliberately unchanged in this task)

- **F1 (hardening, open):** `repr()` of `ParsedSignedEnvelopeV1` includes the whole raw envelope and the signature; `repr()` of `SignedEnvelopeV1` includes the signature, and `SignedPayloadV1` shows every claim. `VerifiedV1Receipt` hides signed bytes and signature but shows identifiers, outcome and `result_digest`. No current code logs them. Phase 2C section 7.9 and `P2C-ACC-08` forbid raw envelope and signature in logs, so the P2C-10 handler must never log these objects, or the owner may require `repr=False`.
- **F2 (hardening, open):** wire errors set `__suppress_context__`, so formatted tracebacks are clean, but `__context__` still references the original exception (for example `JSONDecodeError.doc` holds the whole input). A serializer that walks `__context__` itself would expose it. P2C-10 error handling must not do that.
- **Known limitation (already documented in #72):** an off-curve 32-byte key is answered `INVALID_SIGNATURE`; refusal belongs to the G1 registration gate.

Status at TV3-P2C-17: the P2C-10 handler follows the F1/F2 handling rule; the objects themselves are unchanged (SF-1 in `TV3_DELIVERY_REPORT.md`).

Neither F1 nor F2 is pinned by a test: a test requiring redaction would need a source change outside this task, and a test asserting the current output would lock it in.
