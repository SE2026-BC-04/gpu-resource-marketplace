// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

// Regression and proof for Slither finding 96bc6818 (unused-return, Medium) at src/JobEscrow.sol:259.
//
// `_checkSignature` destructures `ECDSA.tryRecover` as `(address recovered, ECDSA.RecoverError err,)`; the third
// return, `errArg`, is not read. In OpenZeppelin 5.6.1 `errArg` only qualifies two error kinds (the signature length
// for InvalidSignatureLength and the offending `s` for InvalidSignatureS) and is bytes32(0) otherwise. It never
// decides acceptance: the contract rejects every `err != NoError` result and then requires that the recovered
// signer holds QUOTE_SIGNER_ROLE. These tests drive the real `fund` entry point, the only caller of
// `_checkSignature`, and show that every rejected signature reverts with exactly InvalidQuoteSignature and leaves
// state unchanged. This file is evidence for review. It is not an approved waiver and changes no source.

import {JobEscrow} from "../src/JobEscrow.sol";
import {EscrowFixture} from "./JobEscrow.t.sol";

/// Log recording is not part of the shared cheatcode subset, so the two calls used here are declared locally.
interface LogVm {
    struct Log {
        bytes32[] topics;
        bytes data;
        address emitter;
    }

    function recordLogs() external;
    function getRecordedLogs() external returns (Log[] memory);
}

contract JobEscrowQuoteSignatureTest is EscrowFixture {
    LogVm private constant logVm = LogVm(address(uint160(uint256(keccak256("hevm cheat code")))));

    /// secp256k1 group order.
    uint256 private constant N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141;

    event EscrowFunded(
        bytes32 indexed escrowId, address indexed payer, address indexed payee, uint256 amount, uint64 expiresAt
    );

    // ---- helpers -------------------------------------------------------------------------------------------

    function _parts(uint256 key, JobEscrow.Quote memory quote) private view returns (uint8 v, bytes32 r, bytes32 s) {
        return vm.sign(key, _digest(quote));
    }

    /// `signature` is refused with exactly InvalidQuoteSignature, nothing moves and no log is emitted. Afterwards
    /// the genuine signature on the same quote is accepted, so the refusal was caused by `signature` alone.
    function _rejected(JobEscrow.Quote memory quote, bytes memory signature) private {
        bytes32 before = _snapshot(quote.escrowId, bytes32(0));
        uint256 heldBefore = escrow.totalHeld();
        logVm.recordLogs();
        vm.prank(quote.payer);
        vm.expectRevert(JobEscrow.InvalidQuoteSignature.selector);
        escrow.fund(quote, signature);
        assertEq(logVm.getRecordedLogs().length, 0, "a refused fund emitted an event");
        assertEq(_snapshot(quote.escrowId, bytes32(0)), before, "a refused fund changed state");
        assertEq(escrow.totalHeld(), heldBefore, "totalHeld moved");
        _assertState(quote.escrowId, JobEscrow.EscrowState.NONE);
    }

    function _rejectedThenGenuine(JobEscrow.Quote memory quote, bytes memory signature) private {
        _rejected(quote, signature);
        _fund(quote);
        _assertState(quote.escrowId, JobEscrow.EscrowState.FUNDED);
    }

    // ---- accepted path -------------------------------------------------------------------------------------

    function test_valid_authorized_signature_funds() public {
        JobEscrow.Quote memory quote = _quote();
        bytes memory signature = _sign(SIGNER_KEY, quote);
        assertEq(signature.length, 65, "canonical length");
        vm.expectEmit(address(escrow));
        emit EscrowFunded(ID, PAYER, PAYEE, AMOUNT, quote.expiresAt);
        vm.prank(PAYER);
        escrow.fund(quote, signature);
        _assertState(ID, JobEscrow.EscrowState.FUNDED);
        assertEq(escrow.totalHeld(), AMOUNT, "held");
        assertEq(token.balanceOf(address(escrow)), AMOUNT, "balance");
    }

    // ---- length (ECDSA.RecoverError.InvalidSignatureLength) --------------------------------------------------

    function test_signature_length_is_exactly_65() public {
        JobEscrow.Quote memory quote = _quote();
        bytes memory good = _sign(SIGNER_KEY, quote);
        uint256[8] memory lengths = [uint256(0), 1, 64, 66, 97, 130, 1024, 64 + 2];
        for (uint256 i = 0; i < lengths.length; i++) {
            bytes memory sig = new bytes(lengths[i]);
            for (uint256 j = 0; j < sig.length && j < good.length; j++) {
                sig[j] = good[j];
            }
            _rejected(quote, sig);
        }
        _rejectedThenGenuine(quote, new bytes(0));
    }

    function test_empty_signature() public {
        _rejectedThenGenuine(_quote(), "");
    }

    function test_signature_one_byte_short_and_long() public {
        JobEscrow.Quote memory quote = _quote();
        bytes memory good = _sign(SIGNER_KEY, quote);
        bytes memory shorter = new bytes(64);
        for (uint256 i = 0; i < 64; i++) {
            shorter[i] = good[i];
        }
        _rejected(quote, shorter);
        _rejected(quote, abi.encodePacked(good, bytes1(0x00)));
        _rejectedThenGenuine(quote, abi.encodePacked(good, good));
    }

    /// An ERC-2098 compact signature of the authorized signer is a valid signature in that scheme and is still refused.
    function test_erc2098_compact_signature_is_refused() public {
        JobEscrow.Quote memory quote = _quote();
        (uint8 v, bytes32 r, bytes32 s) = _parts(SIGNER_KEY, quote);
        bytes32 vs = bytes32(uint256(s) | (uint256(v - 27) << 255));
        _rejectedThenGenuine(quote, abi.encodePacked(r, vs));
    }

    // ---- invalid S (ECDSA.RecoverError.InvalidSignatureS) ----------------------------------------------------

    /// The malleable twin (n - s, flipped v) recovers to the same authorized signer through ecrecover and is refused.
    function test_high_s_malleable_twin_is_refused() public {
        JobEscrow.Quote memory quote = _quote();
        (uint8 v, bytes32 r, bytes32 s) = _parts(SIGNER_KEY, quote);
        assertTrue(uint256(s) <= N / 2, "vm.sign yields low s");
        bytes32 highS = bytes32(N - uint256(s));
        uint8 flipped = v == 27 ? 28 : 27;
        // Control: ecrecover itself accepts the twin and returns the authorized signer.
        assertEq(ecrecover(_digest(quote), flipped, r, highS), signer, "twin recovers to the signer");
        _rejectedThenGenuine(quote, abi.encodePacked(r, highS, flipped));
    }

    function test_s_at_the_boundary() public {
        JobEscrow.Quote memory quote = _quote();
        (uint8 v, bytes32 r,) = _parts(SIGNER_KEY, quote);
        uint256 half = N / 2;
        _rejected(quote, abi.encodePacked(r, bytes32(half + 1), v));
        _rejected(quote, abi.encodePacked(r, bytes32(type(uint256).max), v));
        _rejectedThenGenuine(quote, abi.encodePacked(r, bytes32(N), v));
    }

    // ---- invalid recovery id ---------------------------------------------------------------------------------

    function test_invalid_recovery_id() public {
        JobEscrow.Quote memory quote = _quote();
        (uint8 v, bytes32 r, bytes32 s) = _parts(SIGNER_KEY, quote);
        uint8[6] memory bad = [uint8(0), 1, 2, 26, 29, 255];
        for (uint256 i = 0; i < bad.length; i++) {
            assertTrue(bad[i] != v, "bad v differs from the genuine v");
            _rejected(quote, abi.encodePacked(r, s, bad[i]));
        }
        // The other valid v (27 or 28) recovers a different address, which holds no role.
        _rejectedThenGenuine(quote, abi.encodePacked(r, s, v == 27 ? uint8(28) : uint8(27)));
    }

    // ---- ecrecover returns the zero address (ECDSA.RecoverError.InvalidSignature) ----------------------------

    function test_zero_recovered_address() public {
        JobEscrow.Quote memory quote = _quote();
        _rejected(quote, abi.encodePacked(bytes32(0), bytes32(0), uint8(27)));
        _rejected(quote, abi.encodePacked(bytes32(0), bytes32(uint256(1)), uint8(28)));
        _rejected(quote, abi.encodePacked(bytes32(N), bytes32(uint256(1)), uint8(27)));
        _rejectedThenGenuine(quote, new bytes(65));
    }

    function test_garbage_r_and_s() public {
        JobEscrow.Quote memory quote = _quote();
        _rejected(
            quote, abi.encodePacked(keccak256("r"), keccak256("s") & bytes32(uint256(type(uint248).max)), uint8(27))
        );
        _rejectedThenGenuine(
            quote, abi.encodePacked(keccak256("r2"), keccak256("s2") & bytes32(uint256(type(uint248).max)), uint8(28))
        );
    }

    // ---- authority: role, not just a valid signature ---------------------------------------------------------

    function test_valid_signature_by_unauthorized_signer() public {
        JobEscrow.Quote memory quote = _quote();
        address other = vm.addr(OTHER_KEY);
        assertTrue(!escrow.hasRole(escrow.QUOTE_SIGNER_ROLE(), other), "no role");
        _rejectedThenGenuine(quote, _sign(OTHER_KEY, quote));
    }

    function test_valid_signature_by_retired_signer() public {
        JobEscrow.Quote memory quote = _quote();
        bytes memory signature = _sign(SIGNER_KEY, quote);
        bytes32 role = escrow.QUOTE_SIGNER_ROLE();
        vm.prank(GOVERNANCE);
        escrow.revokeRole(role, signer);
        assertTrue(escrow.isRetiredQuoteSigner(signer), "retired");
        _rejected(quote, signature);
        // A replacement signer works, the retired one stays refused.
        address replacement = vm.addr(OTHER_KEY);
        _grant(address(escrow), role, replacement);
        _rejected(quote, signature);
        bytes memory replacementSignature = _sign(OTHER_KEY, quote);
        vm.prank(PAYER);
        escrow.fund(quote, replacementSignature);
        _assertState(ID, JobEscrow.EscrowState.FUNDED);
    }

    function test_valid_signature_by_a_non_signer_role_holder() public {
        // Holding another role (BINDER_ROLE) does not authorize quotes.
        uint256 binderKey = 0xC33;
        _grant(address(escrow), escrow.BINDER_ROLE(), vm.addr(binderKey));
        JobEscrow.Quote memory quote = _quote();
        _rejectedThenGenuine(quote, _sign(binderKey, quote));
    }

    /// Makes the RecoverError check load-bearing: even if governance mistakenly granted QUOTE_SIGNER_ROLE to the zero
    /// address, a failed recovery (which yields address(0)) is refused because `err != NoError`, not because of the role.
    function test_error_result_is_refused_even_if_the_zero_address_held_the_role() public {
        _grant(address(escrow), escrow.QUOTE_SIGNER_ROLE(), address(0));
        assertTrue(escrow.hasRole(escrow.QUOTE_SIGNER_ROLE(), address(0)), "zero address holds the role");
        JobEscrow.Quote memory quote = _quote();
        _rejected(quote, abi.encodePacked(bytes32(0), bytes32(0), uint8(27)));
        _rejected(quote, abi.encodePacked(bytes32(0), bytes32(uint256(1)), uint8(0)));
        _rejected(quote, new bytes(64));
        _rejectedThenGenuine(quote, "");
    }

    // ---- signature over a different quote --------------------------------------------------------------------

    /// Each Quote field is mutated after signing. The refusal comes from the signature check, which runs before the
    /// deployment, provider and expiry checks (Q-009), and before any state write.
    function test_each_quote_field_is_bound_by_the_signature() public {
        JobEscrow.Quote memory base = _quote();
        bytes memory signature = _sign(SIGNER_KEY, base);
        for (uint256 field = 0; field < 8; field++) {
            JobEscrow.Quote memory m = _quote();
            if (field == 0) m.escrowId = keccak256("other-escrow");
            else if (field == 1) m.payer = STRANGER;
            else if (field == 2) m.payee = STRANGER;
            else if (field == 3) m.amount = AMOUNT + 1;
            else if (field == 4) m.expiresAt = base.expiresAt + 1;
            else if (field == 5) m.providerRef = keccak256("other-provider");
            else if (field == 6) m.providerVersion = base.providerVersion + 1;
            else m.deploymentId = keccak256("other-deployment");
            _rejected(m, signature);
        }
        // The original, unmutated quote still funds with that signature.
        vm.prank(PAYER);
        escrow.fund(base, signature);
        _assertState(ID, JobEscrow.EscrowState.FUNDED);
    }

    // ---- fuzz ------------------------------------------------------------------------------------------------

    /// Any byte string other than the one canonical signature of an authorized signer is refused with
    /// InvalidQuoteSignature and changes nothing.
    function testFuzz_any_non_canonical_signature_is_refused(bytes calldata signature) public {
        JobEscrow.Quote memory quote = _quote();
        if (keccak256(signature) == keccak256(_sign(SIGNER_KEY, quote))) return;
        _rejected(quote, signature);
    }

    /// Same, for 65-byte strings with arbitrary r, s, v (the only length that reaches ecrecover).
    function testFuzz_any_65_byte_signature_other_than_the_canonical_one_is_refused(bytes32 r, bytes32 s, uint8 v)
        public
    {
        JobEscrow.Quote memory quote = _quote();
        bytes memory signature = abi.encodePacked(r, s, v);
        if (keccak256(signature) == keccak256(_sign(SIGNER_KEY, quote))) return;
        _rejected(quote, signature);
    }

    /// One flipped byte anywhere in the genuine signature is refused.
    function testFuzz_a_flipped_byte_of_the_genuine_signature_is_refused(uint8 position, uint8 mask) public {
        JobEscrow.Quote memory quote = _quote();
        bytes memory signature = _sign(SIGNER_KEY, quote);
        uint8 flip = mask == 0 ? 1 : mask;
        signature[position % 65] = bytes1(uint8(signature[position % 65]) ^ flip);
        _rejected(quote, signature);
    }

    /// A genuine signature of any non-authorized key is refused.
    function testFuzz_signature_of_any_non_authorized_key_is_refused(uint256 key) public {
        key = bound(key, 1, N - 1);
        if (vm.addr(key) == signer) return;
        JobEscrow.Quote memory quote = _quote();
        _rejected(quote, _sign(key, quote));
    }
}
