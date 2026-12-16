// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {ACTION_DOMAIN} from "../src/ActionDigest.sol";
import {JobEscrow} from "../src/JobEscrow.sol";
import {EscrowFixture} from "./JobEscrow.t.sol";

/// C05B preflight, B07-INV-01: a new JobEscrow version is deployed over the same token and registry and the old one is
/// drained (ROLES_DEPLOYMENT.md section 3). The registry and token are shared; the escrow is not. Test values only.
contract JobEscrowDrainTest is EscrowFixture {
    bytes32 private constant DEPLOYMENT_2 = keccak256("escrow-test-deployment-2");
    bytes32 private constant ID_2 = keccak256("escrow-2");
    bytes32 private constant ACTION = keccak256("action-1");
    bytes32 private constant OTHER_ACTION = keccak256("action-2");
    uint256 private constant NEW_SIGNER_KEY = 0xC33;

    JobEscrow private next;

    function setUp() public override {
        super.setUp();
        _mint(PAYER, 2 * CLAIM);
        vm.prank(PAYER);
        token.approve(address(escrow), 2 * AMOUNT);
        next = new JobEscrow(address(token), address(registry), DEPLOYMENT_2, TTL, 1 days, GOVERNANCE);
    }

    function test_a_quote_funds_only_the_version_it_was_signed_for() public {
        _activateNext(signer);
        JobEscrow.Quote memory old = _quote();
        bytes memory signature = _sign(SIGNER_KEY, old);
        vm.prank(PAYER);
        token.approve(address(next), AMOUNT);

        // The same signer serves both versions, so only the EIP-712 domain separates them.
        vm.prank(PAYER);
        vm.expectRevert(JobEscrow.InvalidQuoteSignature.selector);
        next.fund(old, signature);

        assertEq(token.balanceOf(address(next)), 0, "the new version took funds");
        vm.prank(PAYER);
        escrow.fund(old, signature);
    }

    function test_new_version_starts_without_roles_allowance_or_records() public {
        _fund(_quote());

        assertEq(uint256(next.getEscrow(ID).state), 0, "record carried over");
        assertEq(next.totalHeld(), 0, "held carried over");
        assertTrue(!next.hasRole(next.QUOTE_SIGNER_ROLE(), signer), "signer carried over");
        assertTrue(!next.hasRole(next.BINDER_ROLE(), BINDER), "binder carried over");
        assertTrue(!next.hasRole(next.SETTLEMENT_ROLE(), SETTLER), "settler carried over");
        assertEq(token.allowance(PAYER, address(next)), 0, "allowance carried over");

        bytes memory refusal = _unauthorized(BINDER, next.BINDER_ROLE());
        vm.prank(BINDER);
        vm.expectRevert(refusal);
        next.bind(ID, ACTION);
    }

    /// Early pause, before any quote has expired: BOUND still settles and FUNDED is still reclaimed at expiry.
    /// This is an exit under pause, not the drain order of section 3.
    function test_old_obligations_drain_while_the_new_version_takes_funds() public {
        JobEscrow.Quote memory bound = _quote();
        _fund(bound);
        JobEscrow.Quote memory unbound = _quote();
        unbound.escrowId = ID_2;
        _fund(unbound);
        vm.prank(BINDER);
        escrow.bind(ID, ACTION);
        uint256 supply = token.totalSupply();
        uint256 payer = token.balanceOf(PAYER);

        vm.prank(PAUSER);
        escrow.pauseFunding();
        bytes32 signerRole = escrow.QUOTE_SIGNER_ROLE();
        vm.prank(GOVERNANCE);
        escrow.revokeRole(signerRole, signer);

        address newSigner = vm.addr(NEW_SIGNER_KEY);
        _activateNext(newSigner);
        JobEscrow.Quote memory fresh = _quote();
        fresh.deploymentId = DEPLOYMENT_2;
        bytes memory signature = _signFor(next, NEW_SIGNER_KEY, fresh);
        _fundNext(fresh, signature);

        vm.prank(SETTLER);
        escrow.settle(ID, 1, OTHER_ACTION);
        vm.warp(unbound.expiresAt);
        vm.prank(PAYER);
        escrow.reclaimExpired(ID_2);

        assertEq(escrow.totalHeld(), 0, "old version still holds");
        assertEq(token.balanceOf(address(escrow)), 0, "old balance");
        assertEq(next.totalHeld(), AMOUNT, "new version's funds");
        assertEq(token.balanceOf(address(next)), AMOUNT, "new balance");
        assertEq(uint256(next.getEscrow(ID).state), uint256(JobEscrow.EscrowState.FUNDED), "new state");
        assertEq(token.balanceOf(PAYEE), AMOUNT, "payee");
        assertEq(token.balanceOf(PAYER), payer, "payer: one new deposit, one reclaim");
        assertEq(token.totalSupply(), supply, "a version change must not mint or burn");
    }

    /// ROLES_DEPLOYMENT.md section 3, on-chain part of steps 2 to 5: every quote expires, then funding is paused,
    /// then FUNDED is reclaimed and BOUND is settled. Stopping quote issuance and finality are off chain.
    function test_old_escrow_drains_in_order_after_its_quotes_expire() public {
        _fund(_quote());
        JobEscrow.Quote memory unbound = _quote();
        unbound.escrowId = ID_2;
        _fund(unbound);
        vm.prank(BINDER);
        escrow.bind(ID, ACTION);
        JobEscrow.Quote memory unsent = _quote();
        unsent.escrowId = keccak256("escrow-3");
        bytes memory signature = _sign(SIGNER_KEY, unsent);

        vm.warp(unsent.expiresAt);
        _refusedSigned(unsent, signature, PAYER, JobEscrow.QuoteExpired.selector);
        vm.prank(BINDER);
        vm.expectRevert(JobEscrow.QuoteExpired.selector);
        escrow.bind(ID_2, OTHER_ACTION);

        vm.prank(PAUSER);
        escrow.pauseFunding();
        vm.prank(PAYER);
        escrow.reclaimExpired(ID_2);
        vm.prank(SETTLER);
        escrow.settle(ID, 1, OTHER_ACTION);

        assertEq(escrow.totalHeld(), 0, "old version still holds");
        assertEq(token.balanceOf(address(escrow)), 0, "old balance");
        assertEq(token.balanceOf(PAYEE), AMOUNT, "payee");
    }

    function test_action_ids_are_scoped_to_one_version() public {
        _activateNext(signer);
        _fund(_quote());
        JobEscrow.Quote memory quote = _quote();
        quote.deploymentId = DEPLOYMENT_2;
        bytes memory signature = _signFor(next, SIGNER_KEY, quote);
        _fundNext(quote, signature);

        vm.prank(BINDER);
        escrow.bind(ID, ACTION);
        assertEq(next.actionDigestOf(ACTION), bytes32(0), "the old version's action is used on the new one");
        vm.prank(BINDER);
        next.bind(ID, ACTION);

        bytes4 selector = JobEscrow.bind.selector;
        assertEq(
            escrow.actionDigestOf(ACTION),
            keccak256(abi.encode(ACTION_DOMAIN, DEPLOYMENT, address(escrow), selector, ID)),
            "old digest"
        );
        assertEq(
            next.actionDigestOf(ACTION),
            keccak256(abi.encode(ACTION_DOMAIN, DEPLOYMENT_2, address(next), selector, ID)),
            "new digest"
        );
    }

    function _activateNext(address quoteSigner) private {
        _grant(address(next), next.QUOTE_SIGNER_ROLE(), quoteSigner);
        _grant(address(next), next.BINDER_ROLE(), BINDER);
    }

    function _fundNext(JobEscrow.Quote memory quote, bytes memory signature) private {
        vm.prank(PAYER);
        token.approve(address(next), AMOUNT);
        vm.prank(PAYER);
        next.fund(quote, signature);
    }

    /// `_sign` of the fixture, for another escrow instance.
    function _signFor(JobEscrow target, uint256 key, JobEscrow.Quote memory quote)
        private
        returns (bytes memory signature)
    {
        JobEscrow current = escrow;
        escrow = target;
        signature = _sign(key, quote);
        escrow = current;
    }
}
