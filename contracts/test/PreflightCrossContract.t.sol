// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {JobEscrow} from "../src/JobEscrow.sol";
import {ResultAnchor} from "../src/ResultAnchor.sol";
import {EscrowFixture} from "./JobEscrow.t.sol";

/// C05B preflight: the four contracts deployed together, one holder per service role (ROLES_DEPLOYMENT.md section 1).
/// Test values only. The obligations are listed in docs/.../phase3-mvp/c-preflight/C05B_TEST_MAP.md.
contract PreflightCrossContractTest is EscrowFixture {
    address private constant PUBLISHER = address(0x3333A);
    address private constant SETTLER_2 = address(0x5E78);
    address private constant GOVERNANCE_2 = address(0xA11CF);

    bytes32 private constant ID_2 = keccak256("escrow-2");
    bytes32 private constant ACTION = keccak256("action-1");
    bytes32 private constant ACTION_2 = keccak256("action-2");
    bytes32 private constant ANCHOR = keccak256("anchor-1");
    bytes32 private constant COMMITMENT = keccak256("commitment");

    ResultAnchor private anchor;

    function setUp() public override {
        super.setUp();
        anchor = new ResultAnchor(DEPLOYMENT, 1 days, GOVERNANCE);
        _grant(address(anchor), anchor.ANCHOR_PUBLISHER_ROLE(), PUBLISHER);
        _mint(PAYER, 2 * CLAIM);
        vm.prank(PAYER);
        token.approve(address(escrow), 2 * AMOUNT);
    }

    function test_a_service_role_acts_on_no_other_function_or_contract() public {
        _fund(_quote());
        address[9] memory accounts =
            [MINTER, REGISTRAR, signer, BINDER, SETTLER, PAUSER, PUBLISHER, GOVERNANCE, STRANGER];

        for (uint256 i = 0; i < accounts.length; i++) {
            address who = accounts[i];
            uint64 epoch = uint64(block.timestamp / 1 days);
            if (who != MINTER) {
                _denied(
                    who,
                    token.FAUCET_MINTER_ROLE(),
                    address(token),
                    abi.encodeCall(token.mintClaim, (ACTION, who, epoch, uint64((epoch + 1) * 1 days)))
                );
            }
            if (who != REGISTRAR) {
                bytes32 role = registry.REGISTRAR_ROLE();
                address target = address(registry);
                _denied(who, role, target, abi.encodeCall(registry.registerProvider, (ID_2, who, ACTION)));
                _denied(who, role, target, abi.encodeCall(registry.updateProvider, (REF, who, 1, ACTION)));
                _denied(who, role, target, abi.encodeCall(registry.deactivateProvider, (REF, 1, ACTION)));
                _denied(who, role, target, abi.encodeCall(registry.reactivateProvider, (REF, who, 1, ACTION)));
            }
            if (who != BINDER) {
                _denied(who, escrow.BINDER_ROLE(), address(escrow), abi.encodeCall(escrow.bind, (ID, ACTION)));
            }
            if (who != SETTLER) {
                _denied(who, escrow.SETTLEMENT_ROLE(), address(escrow), abi.encodeCall(escrow.settle, (ID, 1, ACTION)));
            }
            if (who != PAUSER) {
                _denied(who, escrow.PAUSER_ROLE(), address(escrow), abi.encodeCall(escrow.pauseFunding, ()));
            }
            if (who != PUBLISHER) {
                _denied(
                    who,
                    anchor.ANCHOR_PUBLISHER_ROLE(),
                    address(anchor),
                    abi.encodeCall(anchor.publish, (ANCHOR, COMMITMENT, 1, ACTION))
                );
            }
            if (who != GOVERNANCE) {
                _denied(who, bytes32(0), address(escrow), abi.encodeCall(escrow.resumeFunding, ()));
                _denied(who, bytes32(0), address(token), abi.encodeCall(token.grantRole, (bytes32("R"), who)));
                _denied(who, bytes32(0), address(registry), abi.encodeCall(registry.grantRole, (bytes32("R"), who)));
                _denied(who, bytes32(0), address(anchor), abi.encodeCall(anchor.grantRole, (bytes32("R"), who)));
                _denied(who, bytes32(0), address(escrow), abi.encodeCall(escrow.grantRole, (bytes32("R"), who)));
            }
        }
    }

    function test_one_action_id_is_consumed_per_contract() public {
        _fund(_quote());
        uint64 epoch = uint64(block.timestamp / 1 days);

        vm.prank(MINTER);
        token.mintClaim(ACTION, STRANGER, epoch, uint64((epoch + 1) * 1 days));
        assertEq(registry.actionDigestOf(ACTION), bytes32(0), "the mint used the registry's ID");
        assertEq(escrow.actionDigestOf(ACTION), bytes32(0), "the mint used the escrow's ID");
        assertEq(anchor.actionDigestOf(ACTION), bytes32(0), "the mint used the anchor's ID");

        vm.prank(REGISTRAR);
        registry.registerProvider(ID_2, PAYEE, ACTION);
        vm.prank(BINDER);
        escrow.bind(ID, ACTION);
        vm.prank(PUBLISHER);
        anchor.publish(ANCHOR, COMMITMENT, 1, ACTION);

        bytes32[4] memory digests = [
            token.actionDigestOf(ACTION),
            registry.actionDigestOf(ACTION),
            escrow.actionDigestOf(ACTION),
            anchor.actionDigestOf(ACTION)
        ];
        for (uint256 i = 0; i < digests.length; i++) {
            assertTrue(digests[i] != bytes32(0), "an accepted action stored no digest");
            for (uint256 j = i + 1; j < digests.length; j++) {
                assertTrue(digests[i] != digests[j], "two contracts stored the same digest");
            }
        }
    }

    function test_a_funding_pause_stops_only_fund_and_bind() public {
        _fund(_quote());
        _fund(_quoteFor(ID_2));
        vm.prank(BINDER);
        escrow.bind(ID, ACTION);
        vm.prank(PAUSER);
        escrow.pauseFunding();

        JobEscrow.Quote memory third = _quoteFor(keccak256("escrow-3"));
        _refused(third, JobEscrow.FundingIsPaused.selector);
        vm.prank(BINDER);
        vm.expectRevert(JobEscrow.FundingIsPaused.selector);
        escrow.bind(ID_2, ACTION_2);

        _mint(STRANGER, CLAIM);
        vm.prank(REGISTRAR);
        registry.updateProvider(REF, STRANGER, 1, _registryAction());
        vm.prank(PUBLISHER);
        anchor.publish(ANCHOR, COMMITMENT, 1, ACTION);
        vm.prank(STRANGER);
        token.transfer(PAYER, 1);
        vm.prank(SETTLER);
        escrow.settle(ID, 1, ACTION_2);
        vm.warp(START + 1800);
        vm.prank(PAYER);
        escrow.reclaimExpired(ID_2);

        assertEq(token.balanceOf(PAYEE), AMOUNT, "the stored payee was not paid");
        assertEq(escrow.totalHeld(), 0, "held");
    }

    /// CONTRACTS.md section 11.3, incident: every service role is revoked.
    function test_after_every_service_role_is_revoked_only_the_payer_exit_and_transfers_remain() public {
        _fund(_quote());
        _fund(_quoteFor(ID_2));
        vm.prank(BINDER);
        escrow.bind(ID, ACTION);
        JobEscrow.Quote memory unsent = _quoteFor(keccak256("escrow-3"));
        bytes memory signature = _sign(SIGNER_KEY, unsent);

        _revoke(address(token), token.FAUCET_MINTER_ROLE(), MINTER);
        _revoke(address(registry), registry.REGISTRAR_ROLE(), REGISTRAR);
        _revoke(address(escrow), escrow.QUOTE_SIGNER_ROLE(), signer);
        _revoke(address(escrow), escrow.BINDER_ROLE(), BINDER);
        _revoke(address(escrow), escrow.SETTLEMENT_ROLE(), SETTLER);
        _revoke(address(anchor), anchor.ANCHOR_PUBLISHER_ROLE(), PUBLISHER);
        _revoke(address(escrow), escrow.PAUSER_ROLE(), PAUSER);

        _denied(PAUSER, escrow.PAUSER_ROLE(), address(escrow), abi.encodeCall(escrow.pauseFunding, ()));
        _refusedSigned(unsent, signature, PAYER, JobEscrow.InvalidQuoteSignature.selector);
        uint64 epoch = uint64(block.timestamp / 1 days);
        _denied(
            MINTER,
            token.FAUCET_MINTER_ROLE(),
            address(token),
            abi.encodeCall(token.mintClaim, (ACTION_2, MINTER, epoch, uint64((epoch + 1) * 1 days)))
        );
        _denied(
            REGISTRAR,
            registry.REGISTRAR_ROLE(),
            address(registry),
            abi.encodeCall(registry.deactivateProvider, (REF, 1, ACTION_2))
        );
        _denied(BINDER, escrow.BINDER_ROLE(), address(escrow), abi.encodeCall(escrow.bind, (ID_2, ACTION_2)));
        _denied(SETTLER, escrow.SETTLEMENT_ROLE(), address(escrow), abi.encodeCall(escrow.settle, (ID, 2, ACTION_2)));
        _denied(
            PUBLISHER,
            anchor.ANCHOR_PUBLISHER_ROLE(),
            address(anchor),
            abi.encodeCall(anchor.publish, (ANCHOR, COMMITMENT, 1, ACTION_2))
        );

        vm.prank(PAYER);
        token.transfer(STRANGER, 1);
        vm.warp(START + 1800);
        vm.prank(PAYER);
        escrow.reclaimExpired(ID_2);

        // The bound deposit has no other exit: it waits for a replacement settlement key, past its expiry too.
        assertEq(escrow.totalHeld(), AMOUNT, "only the bound deposit stays");
        _grant(address(escrow), escrow.SETTLEMENT_ROLE(), SETTLER_2);
        vm.prank(SETTLER_2);
        escrow.settle(ID, 2, ACTION_2);
        assertEq(escrow.totalHeld(), 0, "the replacement key could not finish");
        assertEq(token.balanceOf(PAYEE), 0, "a refund reached the payee");
    }

    function test_anchoring_and_settlement_do_not_depend_on_each_other() public {
        _fund(_quote());
        vm.prank(BINDER);
        escrow.bind(ID, ACTION);
        uint256 beforeEither = vm.snapshotState();

        _revoke(address(anchor), anchor.ANCHOR_PUBLISHER_ROLE(), PUBLISHER);
        vm.prank(SETTLER);
        escrow.settle(ID, 1, ACTION_2);
        _assertState(ID, JobEscrow.EscrowState.PAID);

        assertTrue(vm.revertToState(beforeEither), "snapshot");
        _revoke(address(escrow), escrow.SETTLEMENT_ROLE(), SETTLER);
        vm.prank(PUBLISHER);
        anchor.publish(ANCHOR, COMMITMENT, 1, ACTION_2);
        (bytes32 recorded,) = anchor.getAnchor(ANCHOR);
        assertEq(recorded, COMMITMENT, "not anchored");
        _assertState(ID, JobEscrow.EscrowState.BOUND);
    }

    /// The wallet returns to the quoted one, but the version does not.
    function test_a_restored_provider_wallet_does_not_revive_an_old_version() public {
        _fund(_quote());
        vm.prank(REGISTRAR);
        registry.updateProvider(REF, STRANGER, 1, _registryAction());
        vm.prank(REGISTRAR);
        registry.updateProvider(REF, PAYEE, 2, _registryAction());

        _refused(_quoteFor(ID_2), JobEscrow.ProviderMismatch.selector);
        vm.prank(BINDER);
        vm.expectRevert(JobEscrow.ProviderMismatch.selector);
        escrow.bind(ID, ACTION);

        vm.warp(START + 1800);
        vm.prank(PAYER);
        escrow.reclaimExpired(ID);
        _assertState(ID, JobEscrow.EscrowState.REFUNDED);
    }

    function test_an_escrow_governance_handover_moves_resume_and_grant_rights() public {
        _fund(_quote());
        vm.prank(BINDER);
        escrow.bind(ID, ACTION);
        vm.prank(PAUSER);
        escrow.pauseFunding();
        vm.prank(GOVERNANCE);
        escrow.beginDefaultAdminTransfer(GOVERNANCE_2);
        vm.warp(block.timestamp + 1 days + 1);
        vm.prank(GOVERNANCE_2);
        escrow.acceptDefaultAdminTransfer();

        bytes32 role = escrow.SETTLEMENT_ROLE();
        _denied(GOVERNANCE, bytes32(0), address(escrow), abi.encodeCall(escrow.resumeFunding, ()));
        _denied(GOVERNANCE, bytes32(0), address(escrow), abi.encodeCall(escrow.grantRole, (role, SETTLER_2)));
        vm.prank(GOVERNANCE_2);
        escrow.resumeFunding();
        assertTrue(!escrow.fundingPaused(), "still paused");

        // The new governance's grant works: the new holder settles the bound escrow.
        vm.prank(GOVERNANCE_2);
        escrow.grantRole(role, SETTLER_2);
        vm.prank(SETTLER_2);
        escrow.settle(ID, 1, ACTION_2);
        _assertState(ID, JobEscrow.EscrowState.PAID);
        assertEq(token.balanceOf(PAYEE), AMOUNT, "the new settler did not pay");
    }

    function _quoteFor(bytes32 escrowId) private view returns (JobEscrow.Quote memory quote) {
        quote = _quote();
        quote.escrowId = escrowId;
    }

    function _revoke(address target, bytes32 role, address account) private {
        vm.prank(GOVERNANCE);
        (bool ok,) = target.call(abi.encodeWithSignature("revokeRole(bytes32,address)", role, account));
        assertTrue(ok, "revoke failed");
    }

    /// The call must revert with exactly the access control error of `role`.
    function _denied(address caller, bytes32 role, address target, bytes memory data) private {
        vm.prank(caller);
        (bool ok, bytes memory reason) = target.call(data);
        assertTrue(!ok, "an account without the role was accepted");
        assertEq(keccak256(reason), keccak256(_unauthorized(caller, role)), "refused for another reason");
    }
}
