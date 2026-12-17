// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {IAccessControl} from "@openzeppelin/contracts/access/IAccessControl.sol";

import {ACTION_DOMAIN} from "../src/ActionDigest.sol";
import {ComputeToken} from "../src/ComputeToken.sol";
import {GPURegistry} from "../src/GPURegistry.sol";
import {JobEscrow} from "../src/JobEscrow.sol";
import {EscrowFixture} from "./JobEscrow.t.sol";
import {BaseTest} from "./utils/BaseTest.sol";

/// The rule a broken expectation belongs to. Each one is asserted by its own invariant.
enum Rule {
    CONSERVATION,
    TERMS,
    EDGES,
    ACTIONS,
    ROLES,
    SIGNERS,
    PROVIDER,
    GATES
}

/// The quote signing helper of the fixture, reached through the test contract.
interface IQuoteSigner {
    function signQuote(uint256 key, JobEscrow.Quote calldata quote) external view returns (bytes memory);
}

/// Drives the real escrow with valid and hostile calls and keeps its own model of what must happen. Every escrow call
/// is made in a try block: a call that succeeds against the model, or fails although the model accepts it, is recorded
/// under its rule. The handler itself never reverts, so `fail_on_revert` catches defects of the handler only.
contract EscrowHandler is BaseTest {
    struct Actors {
        address governance;
        address binder;
        address settler;
        address pauser;
        address registrar;
        address stranger;
        address payer;
        address otherPayer;
        address payee;
        address otherPayee;
    }

    /// What really happened in this run. Nothing is counted unless the call did what the model expects.
    struct Counts {
        uint256 funded;
        uint256 bound;
        uint256 paid;
        uint256 refundedBySettle;
        uint256 reclaimed;
        uint256 exitWhilePaused;
        uint256 exitAfterProviderChange;
        uint256 donations;
        uint256 retirements;
        uint256 providerChanges;
        uint256 refusedFund;
        uint256 refusedDoubleFund;
        uint256 refusedExpiredQuote;
        uint256 refusedRetiredSigner;
        uint256 refusedBind;
        uint256 refusedSettle;
        uint256 refusedReplay;
        uint256 refusedEarlyReclaim;
        uint256 refusedReclaim;
        uint256 refusedProvider;
        uint256 refusedPaused;
        uint256 refusedStranger;
    }

    uint8 internal constant PAY = 1;
    uint8 internal constant REFUND = 2;
    uint256 internal constant MAX_AMOUNT = 10e18;
    uint256 internal constant MAX_STEP = 900;

    JobEscrow internal immutable escrow;
    ComputeToken internal immutable token;
    GPURegistry internal immutable registry;
    IQuoteSigner internal immutable signing;

    Actors internal actors;
    bytes32[2] internal refs;

    Counts internal counts;
    mapping(Rule => string) public broken;

    bytes32[] public ids;
    mapping(bytes32 id => JobEscrow.Escrow) internal model;
    bytes32[] public actionIds;
    mapping(bytes32 actionId => bytes32 digest) public actionDigest;
    mapping(address => uint256) public expectedBalance;
    uint256 public donated;
    bool public paused;

    uint256[] internal signerKeys;
    address[] public retiredSigners;
    address[] public outsiders;
    uint256 private _registryActions;

    constructor(
        JobEscrow escrow_,
        IQuoteSigner signing_,
        Actors memory actors_,
        bytes32[2] memory refs_,
        uint256 signerKey
    ) {
        escrow = escrow_;
        token = ComputeToken(escrow_.token());
        registry = GPURegistry(escrow_.registry());
        signing = signing_;
        actors = actors_;
        refs = refs_;
        signerKeys.push(signerKey);
        address[] memory all = holders();
        for (uint256 i = 0; i < all.length; i++) {
            expectedBalance[all[i]] = token.balanceOf(all[i]);
        }
    }

    // ---- views for the invariants ----

    /// Every account that may hold the token besides the escrow.
    function holders() public view returns (address[] memory all) {
        all = new address[](10);
        all[0] = actors.governance;
        all[1] = actors.binder;
        all[2] = actors.settler;
        all[3] = actors.pauser;
        all[4] = actors.registrar;
        all[5] = actors.stranger;
        all[6] = actors.payer;
        all[7] = actors.otherPayer;
        all[8] = actors.payee;
        all[9] = actors.otherPayee;
    }

    function ghost(bytes32 id) external view returns (JobEscrow.Escrow memory) {
        return model[id];
    }

    function tally() external view returns (Counts memory) {
        return counts;
    }

    function idCount() external view returns (uint256) {
        return ids.length;
    }

    function actionCount() external view returns (uint256) {
        return actionIds.length;
    }

    function retiredCount() external view returns (uint256) {
        return retiredSigners.length;
    }

    function outsiderCount() external view returns (uint256) {
        return outsiders.length;
    }

    function activeSigner() public view returns (address) {
        return vm.addr(signerKeys[signerKeys.length - 1]);
    }

    // ---- fund ----

    /// `variant` below 10 asks for a valid quote; the others change one thing each.
    function fund(uint256 variant, uint256 payerSeed, uint256 providerSeed, uint256 amount, uint256 lifetime) public {
        variant = bound(variant, 0, 19);
        (JobEscrow.Quote memory quote, address caller, uint256 key) =
            _buildQuote(variant, payerSeed, providerSeed, amount, lifetime);

        bytes memory signature = signing.signQuote(key, quote);
        bool fresh = model[quote.escrowId].state == JobEscrow.EscrowState.NONE;
        bool signed = key == signerKeys[signerKeys.length - 1];
        bool registered = _registered(quote.providerRef, quote.providerVersion, quote.payee);
        bool live = block.timestamp < quote.expiresAt;
        bool ok = !paused && caller == quote.payer && quote.amount != 0 && fresh && signed && registered && live
            && quote.expiresAt - block.timestamp <= escrow.maxQuoteTtl() && quote.deploymentId == escrow.deploymentId();

        vm.prank(caller);
        try escrow.fund(quote, signature) {
            if (ok) {
                _recordFunded(quote);
                return;
            }
            if (paused) _break(Rule.GATES, "funded while paused");
            if (caller != quote.payer) _break(Rule.ROLES, "funded for another payer");
            if (!fresh) _break(Rule.EDGES, "funded a used escrow ID");
            if (!signed) _break(Rule.SIGNERS, "funded with a quote of a non-signer");
            if (!registered) _break(Rule.PROVIDER, "funded against the registry");
            if (!live) _break(Rule.GATES, "funded an expired quote");
            _break(Rule.TERMS, "funded refused terms");
        } catch {
            if (ok) return _break(Rule.GATES, "a valid fund was refused");
            counts.refusedFund++;
            if (!fresh) counts.refusedDoubleFund++;
            if (!live) counts.refusedExpiredQuote++;
            if (!signed && _isRetired(vm.addr(key))) counts.refusedRetiredSigner++;
            if (!registered) counts.refusedProvider++;
            if (paused) counts.refusedPaused++;
        }
    }

    function _buildQuote(uint256 variant, uint256 payerSeed, uint256 providerSeed, uint256 amount, uint256 lifetime)
        private
        view
        returns (JobEscrow.Quote memory quote, address caller, uint256 key)
    {
        bytes32 ref = refs[providerSeed % 2];
        (address wallet, uint64 version,) = registry.getProvider(ref);
        quote = JobEscrow.Quote({
            escrowId: keccak256(abi.encode("escrow", ids.length)),
            payer: payerSeed % 2 == 0 ? actors.payer : actors.otherPayer,
            payee: wallet,
            amount: bound(amount, 1, MAX_AMOUNT),
            expiresAt: uint64(block.timestamp + bound(lifetime, 1, escrow.maxQuoteTtl())),
            providerRef: ref,
            providerVersion: version,
            deploymentId: escrow.deploymentId()
        });
        caller = quote.payer;
        key = signerKeys[signerKeys.length - 1];

        if (variant == 10 && ids.length != 0) quote.escrowId = ids[payerSeed % ids.length];
        else if (variant == 11) quote.expiresAt = uint64(block.timestamp - lifetime % 2);
        else if (variant == 12) quote.expiresAt = uint64(block.timestamp + escrow.maxQuoteTtl() + 1);
        else if (variant == 13) quote.amount = 0;
        else if (variant == 14) key = signerKeys.length > 1 ? signerKeys[amount % (signerKeys.length - 1)] : 0xDEAD;
        else if (variant == 15) quote.providerVersion = version + (lifetime % 2 == 0 ? 1 : type(uint64).max - version);
        else if (variant == 16) quote.payee = actors.stranger;
        else if (variant == 17) quote.deploymentId = keccak256("another deployment");
        else if (variant == 18) caller = actors.stranger;
        else if (variant == 19) key = 0xDEAD;
    }

    function _recordFunded(JobEscrow.Quote memory quote) private {
        ids.push(quote.escrowId);
        model[quote.escrowId] = JobEscrow.Escrow(
            JobEscrow.EscrowState.FUNDED,
            quote.payer,
            quote.payee,
            quote.amount,
            quote.expiresAt,
            quote.providerRef,
            quote.providerVersion
        );
        expectedBalance[quote.payer] -= quote.amount;
        counts.funded++;
    }

    // ---- bind ----

    function bind(uint256 idSeed, uint256 actionSeed) public {
        bytes32 id = _pick(idSeed, JobEscrow.EscrowState.FUNDED);
        bytes32 actionId = _action(actionSeed);
        JobEscrow.Escrow memory terms = model[id];
        bool unused = actionId != bytes32(0) && actionDigest[actionId] == bytes32(0);
        bool funded = terms.state == JobEscrow.EscrowState.FUNDED;
        bool live = block.timestamp < terms.expiresAt;
        bool registered = _registered(terms.providerRef, terms.providerVersion, terms.payee);
        bool ok = unused && !paused && funded && live && registered;

        vm.prank(actors.binder);
        try escrow.bind(id, actionId) {
            if (ok) {
                _recordAction(
                    actionId, abi.encode(ACTION_DOMAIN, escrow.deploymentId(), escrow, escrow.bind.selector, id)
                );
                model[id].state = JobEscrow.EscrowState.BOUND;
                counts.bound++;
                return;
            }
            if (!unused) _break(Rule.ACTIONS, "bind took a used or zero action ID");
            if (paused) _break(Rule.GATES, "bound while paused");
            if (!funded) _break(Rule.EDGES, "bound an escrow that is not FUNDED");
            else if (!live) _break(Rule.GATES, "bound an expired escrow");
            if (funded && !registered) _break(Rule.PROVIDER, "bound against the registry");
        } catch {
            if (ok) return _break(Rule.GATES, "a valid bind was refused");
            counts.refusedBind++;
            if (!unused && actionId != bytes32(0)) counts.refusedReplay++;
            if (paused) counts.refusedPaused++;
            if (funded && !registered) counts.refusedProvider++;
        }
    }

    // ---- settle ----

    function settle(uint256 idSeed, uint256 decisionSeed, uint256 actionSeed) public {
        bytes32 id = _pick(idSeed, JobEscrow.EscrowState.BOUND);
        bytes32 actionId = _action(actionSeed);
        uint8 decision = decisionSeed % 8 < 6 ? uint8(1 + decisionSeed % 2) : uint8(decisionSeed % 8 == 6 ? 0 : 3);
        JobEscrow.Escrow memory terms = model[id];
        bool unused = actionId != bytes32(0) && actionDigest[actionId] == bytes32(0);
        bool isBound = terms.state == JobEscrow.EscrowState.BOUND;
        bool known = decision == PAY || decision == REFUND;
        bool ok = unused && isBound && known;

        vm.prank(actors.settler);
        try escrow.settle(id, decision, actionId) {
            if (ok) {
                _recordAction(
                    actionId,
                    abi.encode(ACTION_DOMAIN, escrow.deploymentId(), escrow, escrow.settle.selector, id, decision)
                );
                _recordSettled(id, decision);
                return;
            }
            if (!unused) _break(Rule.ACTIONS, "settle took a used or zero action ID");
            if (!isBound) _break(Rule.EDGES, "settled an escrow that is not BOUND");
            if (!known) _break(Rule.EDGES, "settled with an unknown decision");
        } catch {
            if (ok) return _break(Rule.GATES, "a valid settle was refused");
            counts.refusedSettle++;
            if (!unused && actionId != bytes32(0)) counts.refusedReplay++;
        }
    }

    function _recordSettled(bytes32 id, uint8 decision) private {
        JobEscrow.Escrow storage terms = model[id];
        if (decision == PAY) {
            terms.state = JobEscrow.EscrowState.PAID;
            expectedBalance[terms.payee] += terms.amount;
            counts.paid++;
        } else {
            terms.state = JobEscrow.EscrowState.REFUNDED;
            expectedBalance[terms.payer] += terms.amount;
            counts.refundedBySettle++;
        }
        _countExit(terms);
    }

    // ---- reclaim ----

    /// `callerSeed` picks the stored payer three times out of four.
    function reclaim(uint256 idSeed, uint256 callerSeed) public {
        bytes32 id = _pick(idSeed, JobEscrow.EscrowState.FUNDED);
        JobEscrow.Escrow memory terms = model[id];
        address caller = callerSeed % 4 != 0 ? terms.payer : holders()[(callerSeed >> 2) % 10];
        bool isPayer = terms.state != JobEscrow.EscrowState.NONE && caller == terms.payer;
        bool funded = terms.state == JobEscrow.EscrowState.FUNDED;
        bool expired = block.timestamp >= terms.expiresAt;
        bool ok = isPayer && funded && expired;

        vm.prank(caller);
        try escrow.reclaimExpired(id) {
            if (ok) {
                model[id].state = JobEscrow.EscrowState.REFUNDED;
                expectedBalance[terms.payer] += terms.amount;
                counts.reclaimed++;
                _countExit(terms);
                return;
            }
            if (!isPayer) _break(Rule.ROLES, "reclaimed by another account");
            if (!funded) _break(Rule.EDGES, "reclaimed an escrow that is not FUNDED");
            else if (!expired) _break(Rule.GATES, "reclaimed before expiry");
        } catch {
            if (ok) return _break(Rule.GATES, "a valid reclaim was refused");
            counts.refusedReclaim++;
            if (isPayer && funded) counts.refusedEarlyReclaim++;
        }
    }

    // ---- time, donations, pause ----

    function passTime(uint256 secondsAhead) public {
        vm.warp(block.timestamp + bound(secondsAhead, 1, MAX_STEP));
    }

    /// Moves forward to one second before, exactly to, or one second after the expiry of an open escrow.
    function passToExpiry(uint256 idSeed, uint256 offset) public {
        bytes32 id = _pick(idSeed, JobEscrow.EscrowState.FUNDED);
        uint256 at = uint256(model[id].expiresAt) + offset % 3;
        if (at > block.timestamp + 1 && at - 1 <= block.timestamp + escrow.maxQuoteTtl()) vm.warp(at - 1);
    }

    function donate(uint256 payerSeed, uint256 amount) public {
        address from = payerSeed % 2 == 0 ? actors.payer : actors.otherPayer;
        amount = bound(amount, 1, 1e18);
        if (token.balanceOf(from) < amount) return;
        vm.prank(from);
        if (!token.transfer(address(escrow), amount)) return;
        expectedBalance[from] -= amount;
        donated += amount;
        counts.donations++;
    }

    /// One call in four pauses, so that funding stays open most of the time.
    function setPause(uint256 seed) public {
        bool pause = seed % 4 == 0;
        vm.prank(pause ? actors.pauser : actors.governance);
        if (pause) {
            try escrow.pauseFunding() {
                paused = true;
            } catch {
                _break(Rule.GATES, "the pauser could not pause");
            }
        } else {
            try escrow.resumeFunding() {
                paused = false;
            } catch {
                _break(Rule.GATES, "governance could not resume");
            }
        }
    }

    // ---- roles ----

    /// An account without the role tries a privileged call. The fuzzed address and the holders of the other roles are
    /// used in turn.
    function callWithoutRole(address who, uint256 callSeed, uint256 idSeed, uint256 actionSeed) public {
        if (actionSeed % 2 == 0) who = holders()[(actionSeed >> 1) % 10];
        if (who == address(vm)) return;
        bytes32 id = _pick(idSeed, callSeed % 2 == 0 ? JobEscrow.EscrowState.FUNDED : JobEscrow.EscrowState.BOUND);
        bytes32 actionId = keccak256(abi.encode("unauthorized", actionSeed));
        (bytes memory data, address holder, bytes32 role) = _privileged(callSeed % 4, id, actionId);
        if (who == holder) return;
        outsiders.push(who);

        vm.prank(who);
        (bool ok, bytes memory result) = address(escrow).call(data);
        if (ok) return _break(Rule.ROLES, "a privileged call succeeded without the role");
        bytes memory expected =
            abi.encodeWithSelector(IAccessControl.AccessControlUnauthorizedAccount.selector, who, role);
        if (keccak256(result) != keccak256(expected)) return _break(Rule.ROLES, "refused for another reason");
        counts.refusedStranger++;
    }

    function _privileged(uint256 which, bytes32 id, bytes32 actionId)
        private
        view
        returns (bytes memory data, address holder, bytes32 role)
    {
        if (which == 0) return (abi.encodeCall(escrow.bind, (id, actionId)), actors.binder, escrow.BINDER_ROLE());
        if (which == 1) {
            return (abi.encodeCall(escrow.settle, (id, PAY, actionId)), actors.settler, escrow.SETTLEMENT_ROLE());
        }
        if (which == 2) return (abi.encodeCall(escrow.pauseFunding, ()), actors.pauser, escrow.PAUSER_ROLE());
        return (abi.encodeCall(escrow.resumeFunding, ()), actors.governance, bytes32(0));
    }

    // ---- quote signers ----

    /// The current signer is revoked or renounces, governance tries to give the role back, and a new key replaces it.
    /// One call in four does this.
    function retireSigner(uint256 seed) public {
        if (seed % 4 != 0) return;
        bytes32 role = escrow.QUOTE_SIGNER_ROLE();
        address old = activeSigner();
        bool renounce = (seed >> 2) % 2 == 0;
        vm.prank(renounce ? old : actors.governance);
        if (renounce) escrow.renounceRole(role, old);
        else escrow.revokeRole(role, old);
        retiredSigners.push(old);
        counts.retirements++;

        vm.prank(actors.governance);
        try escrow.grantRole(role, old) {
            _break(Rule.SIGNERS, "a retired signer got the role again");
        } catch {}

        uint256 next = signerKeys[signerKeys.length - 1] + 1;
        signerKeys.push(next);
        vm.prank(actors.governance);
        escrow.grantRole(role, vm.addr(next));
    }

    // ---- provider changes ----

    /// Updates, deactivates or reactivates one provider. Half of the calls change nothing, so that quotes stay usable.
    function changeProvider(uint256 providerSeed, uint256 change) public {
        change = bound(change, 0, 5);
        if (change > 2) return;
        bytes32 ref = refs[providerSeed % 2];
        (, uint64 version, bool active) = registry.getProvider(ref);
        address wallet = (providerSeed >> 1) % 2 == 0 ? actors.payee : actors.otherPayee;
        bytes32 actionId = keccak256(abi.encode("handler-registry", ++_registryActions));

        vm.prank(actors.registrar);
        if (!active) registry.reactivateProvider(ref, wallet, version, actionId);
        else if (change == 0) registry.deactivateProvider(ref, version, actionId);
        else registry.updateProvider(ref, wallet, version, actionId);
        counts.providerChanges++;
    }

    // ---- model helpers ----

    /// Mostly an escrow the model holds in `wanted`, otherwise any escrow ID, one never funded included.
    function _pick(uint256 seed, JobEscrow.EscrowState wanted) private view returns (bytes32) {
        uint256 n = ids.length;
        if (n == 0) return keccak256("never funded");
        if (seed % 5 != 0) {
            uint256 start = (seed >> 3) % n;
            for (uint256 i = 0; i < n; i++) {
                bytes32 id = ids[(start + i) % n];
                if (model[id].state == wanted) return id;
            }
        }
        uint256 any = (seed >> 3) % (n + 1);
        return any == n ? keccak256("never funded") : ids[any];
    }

    /// Mostly a new action ID; sometimes a used one or zero.
    function _action(uint256 seed) private view returns (bytes32) {
        if (seed % 8 == 0 && actionIds.length != 0) return actionIds[(seed >> 3) % actionIds.length];
        if (seed % 8 == 1) return bytes32(0);
        return keccak256(abi.encode("action", actionIds.length));
    }

    function _recordAction(bytes32 actionId, bytes memory preimage) private {
        actionDigest[actionId] = keccak256(preimage);
        actionIds.push(actionId);
        if (escrow.actionDigestOf(actionId) != keccak256(preimage)) {
            _break(Rule.ACTIONS, "digest is not the formula's");
        }
    }

    function _registered(bytes32 ref, uint64 version, address payee) private view returns (bool) {
        (address wallet, uint64 current, bool active) = registry.getProvider(ref);
        return active && current == version && wallet == payee;
    }

    function _isRetired(address account) private view returns (bool) {
        for (uint256 i = 0; i < retiredSigners.length; i++) {
            if (retiredSigners[i] == account) return true;
        }
        return false;
    }

    function _countExit(JobEscrow.Escrow memory terms) private {
        if (paused) counts.exitWhilePaused++;
        if (!_registered(terms.providerRef, terms.providerVersion, terms.payee)) counts.exitAfterProviderChange++;
    }

    function _break(Rule rule, string memory what) private {
        if (bytes(broken[rule]).length == 0) broken[rule] = what;
    }
}

/// C04C: stateful invariants of JobEscrow over the real ComputeToken and GPURegistry. Every number is a test value.
///
/// forge-config: default.invariant.runs = 512
/// forge-config: default.invariant.depth = 100
/// forge-config: default.invariant.fail-on-revert = true
contract JobEscrowInvariantTest is EscrowFixture {
    struct FuzzSelector {
        address addr;
        bytes4[] selectors;
    }

    address internal constant OTHER_PAYER = address(0xCA12);
    address internal constant OTHER_PAYEE = address(0xBEE2);
    bytes32 internal constant OTHER_REF = keccak256("provider-ref-2");
    uint256 internal constant PAYER_FUNDS = 1100e18;

    EscrowHandler internal handler;
    uint256 internal supply;

    event Edges(uint256 funded, uint256 bound, uint256 paid, uint256 refundedBySettle, uint256 reclaimed);
    event Tally(EscrowHandler.Counts counts);

    function setUp() public override {
        super.setUp();
        vm.prank(REGISTRAR);
        registry.registerProvider(OTHER_REF, OTHER_PAYEE, _registryAction());
        _mint(PAYER, PAYER_FUNDS - CLAIM);
        _mint(OTHER_PAYER, PAYER_FUNDS);
        vm.prank(PAYER);
        token.approve(address(escrow), type(uint256).max);
        vm.prank(OTHER_PAYER);
        token.approve(address(escrow), type(uint256).max);
        supply = token.totalSupply();

        EscrowHandler.Actors memory actors = EscrowHandler.Actors(
            GOVERNANCE, BINDER, SETTLER, PAUSER, REGISTRAR, STRANGER, PAYER, OTHER_PAYER, PAYEE, OTHER_PAYEE
        );
        handler = new EscrowHandler(escrow, IQuoteSigner(address(this)), actors, [REF, OTHER_REF], SIGNER_KEY);
    }

    function signQuote(uint256 key, JobEscrow.Quote calldata quote) external view returns (bytes memory) {
        return _sign(key, quote);
    }

    function targetContracts() public view returns (address[] memory targets) {
        targets = new address[](1);
        targets[0] = address(handler);
    }

    /// `fund`, `bind` and `settle` are listed twice so that lifecycles complete often.
    function targetSelectors() public view returns (FuzzSelector[] memory targets) {
        bytes4[] memory selectors = new bytes4[](14);
        selectors[0] = EscrowHandler.fund.selector;
        selectors[1] = EscrowHandler.fund.selector;
        selectors[2] = EscrowHandler.bind.selector;
        selectors[3] = EscrowHandler.bind.selector;
        selectors[4] = EscrowHandler.settle.selector;
        selectors[5] = EscrowHandler.settle.selector;
        selectors[6] = EscrowHandler.reclaim.selector;
        selectors[7] = EscrowHandler.passTime.selector;
        selectors[8] = EscrowHandler.passToExpiry.selector;
        selectors[9] = EscrowHandler.donate.selector;
        selectors[10] = EscrowHandler.setPause.selector;
        selectors[11] = EscrowHandler.callWithoutRole.selector;
        selectors[12] = EscrowHandler.retireSigner.selector;
        selectors[13] = EscrowHandler.changeProvider.selector;
        targets = new FuzzSelector[](1);
        targets[0] = FuzzSelector(address(handler), selectors);
    }

    // ---- invariants ----

    /// INV-04, 05: the books equal the open escrows, and the balance covers them plus exactly what was donated.
    function invariant_conservation_of_held_funds() public view {
        _holds(Rule.CONSERVATION);
        uint256 open;
        for (uint256 i = 0; i < handler.idCount(); i++) {
            JobEscrow.Escrow memory expected = handler.ghost(handler.ids(i));
            if (expected.state == JobEscrow.EscrowState.FUNDED || expected.state == JobEscrow.EscrowState.BOUND) {
                open += expected.amount;
            }
        }
        assertEq(escrow.totalHeld(), open, "totalHeld is not the open escrows");
        assertTrue(token.balanceOf(address(escrow)) >= escrow.totalHeld(), "totalHeld exceeds the balance");
        assertEq(token.balanceOf(address(escrow)), open + handler.donated(), "balance");
    }

    /// INV-07: nothing is minted or burned, and every account holds exactly what the model gives it.
    function invariant_tokens_go_only_where_the_terms_say() public view {
        assertEq(token.totalSupply(), supply, "supply changed");
        uint256 sum = token.balanceOf(address(escrow));
        address[] memory all = handler.holders();
        for (uint256 i = 0; i < all.length; i++) {
            assertEq(token.balanceOf(all[i]), handler.expectedBalance(all[i]), "account balance");
            sum += token.balanceOf(all[i]);
        }
        assertEq(sum, supply, "tokens left the known accounts");
    }

    function invariant_terms_are_immutable() public view {
        _holds(Rule.TERMS);
        for (uint256 i = 0; i < handler.idCount(); i++) {
            bytes32 id = handler.ids(i);
            JobEscrow.Escrow memory stored = escrow.getEscrow(id);
            JobEscrow.Escrow memory expected = handler.ghost(id);
            assertEq(stored.payer, expected.payer, "payer");
            assertEq(stored.payee, expected.payee, "payee");
            assertEq(stored.amount, expected.amount, "amount");
            assertEq(uint256(stored.expiresAt), expected.expiresAt, "expiresAt");
            assertEq(stored.providerRef, expected.providerRef, "providerRef");
            assertEq(uint256(stored.providerVersion), expected.providerVersion, "providerVersion");
        }
    }

    /// INV-06, 08: only NONE -> FUNDED -> BOUND -> PAID or REFUNDED and FUNDED -> REFUNDED; terminal states stay.
    function invariant_states_follow_legal_edges_once() public view {
        _holds(Rule.EDGES);
        for (uint256 i = 0; i < handler.idCount(); i++) {
            bytes32 id = handler.ids(i);
            assertEq(uint256(escrow.getEscrow(id).state), uint256(handler.ghost(id).state), "state");
        }
        assertEq(uint256(escrow.getEscrow(keccak256("never funded")).state), 0, "unfunded ID has a state");
    }

    /// INV-15, 16
    function invariant_action_ids_are_used_once() public view {
        _holds(Rule.ACTIONS);
        for (uint256 i = 0; i < handler.actionCount(); i++) {
            bytes32 actionId = handler.actionIds(i);
            assertEq(escrow.actionDigestOf(actionId), handler.actionDigest(actionId), "digest changed");
        }
        assertEq(escrow.actionDigestOf(bytes32(0)), bytes32(0), "zero action ID");
    }

    /// INV-10
    function invariant_only_role_holders_have_effects() public view {
        _holds(Rule.ROLES);
        assertTrue(escrow.fundingPaused() == handler.paused(), "pause flag");
        assertEq(escrow.defaultAdmin(), GOVERNANCE, "admin");
        assertTrue(escrow.hasRole(escrow.BINDER_ROLE(), BINDER), "binder");
        assertTrue(escrow.hasRole(escrow.SETTLEMENT_ROLE(), SETTLER), "settler");
        assertTrue(escrow.hasRole(escrow.PAUSER_ROLE(), PAUSER), "pauser");
        for (uint256 i = 0; i < handler.outsiderCount(); i++) {
            address who = handler.outsiders(i);
            if (who != BINDER) assertTrue(!escrow.hasRole(escrow.BINDER_ROLE(), who), "gained binder");
            if (who != SETTLER) assertTrue(!escrow.hasRole(escrow.SETTLEMENT_ROLE(), who), "gained settlement");
            if (who != PAUSER) assertTrue(!escrow.hasRole(escrow.PAUSER_ROLE(), who), "gained pauser");
        }
    }

    /// INV-17
    function invariant_retired_signers_stay_retired() public view {
        _holds(Rule.SIGNERS);
        for (uint256 i = 0; i < handler.retiredCount(); i++) {
            address old = handler.retiredSigners(i);
            assertTrue(escrow.isRetiredQuoteSigner(old), "not marked");
            assertTrue(!escrow.hasRole(escrow.QUOTE_SIGNER_ROLE(), old), "retired signer holds the role");
        }
        assertTrue(!escrow.isRetiredQuoteSigner(handler.activeSigner()), "the live signer is marked");
    }

    /// INV-12: a registry change refuses new funding and binding. The exits are proved open below.
    function invariant_provider_changes_refuse_new_commitments() public view {
        _holds(Rule.PROVIDER);
    }

    /// INV-08, 13, 14: pause and expiry refuse exactly fund and bind; reclaim opens at `expiresAt`, never earlier.
    function invariant_pause_and_expiry_gate_the_right_calls() public view {
        _holds(Rule.GATES);
    }

    /// Every FUNDED escrow can be reclaimed by its payer from `expiresAt` and every BOUND escrow can be settled, both
    /// ways, in whatever pause and registry state the sequence left. The exits are run and then rolled back.
    function invariant_every_open_escrow_can_exit() public {
        for (uint256 i = 0; i < handler.idCount(); i++) {
            bytes32 id = handler.ids(i);
            JobEscrow.Escrow memory stored = escrow.getEscrow(id);
            if (stored.state == JobEscrow.EscrowState.FUNDED) {
                _proveExit(
                    stored.payer,
                    abi.encodeCall(escrow.reclaimExpired, (id)),
                    stored.expiresAt > block.timestamp ? stored.expiresAt : block.timestamp
                );
            } else if (stored.state == JobEscrow.EscrowState.BOUND) {
                for (uint8 decision = 1; decision <= 2; decision++) {
                    bytes32 actionId = keccak256(abi.encode("exit", id, decision));
                    _proveExit(SETTLER, abi.encodeCall(escrow.settle, (id, decision, actionId)), block.timestamp);
                }
            }
        }
    }

    function _proveExit(address caller, bytes memory data, uint256 at) private {
        uint256 snapshot = vm.snapshotState();
        uint256 held = escrow.totalHeld();
        vm.warp(at);
        vm.prank(caller);
        (bool ok,) = address(escrow).call(data);
        assertTrue(ok, "an open escrow has no exit");
        assertTrue(escrow.totalHeld() < held, "the exit released nothing");
        vm.revertToState(snapshot);
    }

    function _holds(Rule rule) private view {
        string memory what = handler.broken(rule);
        require(bytes(what).length == 0, what);
    }

    /// Logs what the run really did. The edges are asserted deterministically below, not per random run.
    function afterInvariant() public {
        EscrowHandler.Counts memory c = handler.tally();
        emit Edges(c.funded, c.bound, c.paid, c.refundedBySettle, c.reclaimed);
        emit Tally(c);
    }

    // ---- the handler is not vacuous ----

    /// Each state edge and each hostile case really happens through the handler's own functions.
    function test_handler_reaches_every_edge_and_refusal() public {
        _lifecycles();
        _hostileCalls();
        _changesAndExits();

        EscrowHandler.Counts memory c = handler.tally();
        emit Tally(c);
        uint256[22] memory all = abi.decode(abi.encode(c), (uint256[22]));
        for (uint256 i = 0; i < all.length; i++) {
            assertTrue(all[i] != 0, string.concat("never happened: count ", vm.toString(i)));
        }
        _assertAllInvariants();
    }

    /// Escrow 0 is paid, escrow 1 refunded by settlement, escrow 2 reclaimed. `seed` 8k + 2 is a new action ID.
    function _lifecycles() private {
        handler.fund(0, 0, 0, 5e18, 600);
        handler.bind(1, 2);
        handler.bind(1, 8); // a used action ID
        handler.settle(1, 0, 2);
        handler.fund(0, 1, 1, 5e18, 600);
        handler.bind(1, 2);
        handler.settle(1, 1, 2);
        handler.fund(0, 0, 0, 5e18, 600);
        handler.reclaim(1, 1); // early
        handler.passToExpiry(1, 1);
        handler.reclaim(1, 1);
    }

    function _hostileCalls() private {
        handler.fund(10, 0, 0, 5e18, 600); // double fund
        handler.fund(11, 0, 0, 5e18, 600); // expired quote
        handler.settle(5, 0, 2); // out of state
        handler.callWithoutRole(STRANGER, 0, 1, 3);
        handler.donate(0, 1e18);
    }

    function _changesAndExits() private {
        handler.fund(0, 0, 0, 5e18, 600); // escrow 3, left FUNDED
        handler.fund(0, 0, 0, 5e18, 600); // escrow 4, to be BOUND
        handler.bind((4 << 3) + 1, 2);
        handler.retireSigner(4);
        handler.fund(14, 0, 0, 5e18, 600); // quote of the retired signer
        handler.changeProvider(0, 0); // deactivate the first provider
        handler.fund(0, 0, 0, 5e18, 600); // refused by the registry
        handler.bind(1, 2); // refused by the registry
        handler.setPause(0);
        handler.fund(0, 0, 1, 5e18, 600); // refused by the pause
        handler.settle(1, 0, 2); // exit while paused after the provider change
        handler.passToExpiry(1, 1);
        handler.reclaim(1, 1);
    }

    function _assertAllInvariants() private {
        invariant_conservation_of_held_funds();
        invariant_tokens_go_only_where_the_terms_say();
        invariant_terms_are_immutable();
        invariant_states_follow_legal_edges_once();
        invariant_action_ids_are_used_once();
        invariant_only_role_holders_have_effects();
        invariant_retired_signers_stay_retired();
        invariant_provider_changes_refuse_new_commitments();
        invariant_pause_and_expiry_gate_the_right_calls();
        invariant_every_open_escrow_can_exit();
    }

    // ---- the checks can fail ----

    /// Funds that leave the escrow without a settlement break both money invariants.
    function test_money_invariants_detect_a_drain() public {
        handler.fund(0, 0, 0, 5e18, 600);
        vm.prank(address(escrow));
        assertTrue(token.transfer(STRANGER, 1), "drain");
        vm.expectRevert();
        this.invariant_conservation_of_held_funds();
        vm.expectRevert();
        this.invariant_tokens_go_only_where_the_terms_say();
    }

    /// A transition and an action ID that the model did not see are detected.
    function test_state_invariants_detect_an_unexpected_transition() public {
        handler.fund(0, 0, 0, 5e18, 600);
        this.invariant_states_follow_legal_edges_once();
        bytes32 id = handler.ids(0); // read before the prank, which the next call consumes
        vm.prank(BINDER);
        escrow.bind(id, keccak256("outside the model"));
        vm.expectRevert(bytes("state"));
        this.invariant_states_follow_legal_edges_once();
    }

    /// A pause and a role change that the model did not see are detected.
    function test_role_invariants_detect_an_unexpected_change() public {
        handler.fund(0, 0, 0, 5e18, 600);
        vm.prank(PAUSER);
        escrow.pauseFunding();
        vm.expectRevert(bytes("pause flag"));
        this.invariant_only_role_holders_have_effects();

        bytes32 role = escrow.QUOTE_SIGNER_ROLE();
        address live = handler.activeSigner();
        vm.prank(GOVERNANCE);
        escrow.revokeRole(role, live);
        vm.expectRevert(bytes("the live signer is marked"));
        this.invariant_retired_signers_stay_retired();
    }

    /// Without the settlement role the exit proof fails, so it does run the exit.
    function test_exit_invariant_detects_a_missing_exit() public {
        handler.fund(0, 0, 0, 5e18, 600);
        handler.bind(1, 2);
        bytes32 role = escrow.SETTLEMENT_ROLE();
        vm.prank(GOVERNANCE);
        escrow.revokeRole(role, SETTLER);
        vm.expectRevert(bytes("an open escrow has no exit"));
        this.invariant_every_open_escrow_can_exit();
    }
}
