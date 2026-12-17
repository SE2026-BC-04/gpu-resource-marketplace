// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {ComputeToken} from "../src/ComputeToken.sol";
import {GPURegistry} from "../src/GPURegistry.sol";
import {JobEscrow} from "../src/JobEscrow.sol";
import {BaseTest} from "./utils/BaseTest.sol";

/// C-ABI vectors/quote.json (Q-001..Q-022, T-001..T-005) and the JobEscrow cases of vectors/action_digest.json
/// (AD-006, AD-007, AD-N029..N037), through the real contracts. JobEscrow is built at the vectors' address and chain.
contract JobEscrowVectorsTest is BaseTest {
    address internal constant GOVERNANCE = address(0xA11CE);
    address internal constant OPERATOR = address(0x0B0B);
    uint256 internal constant QUOTE_CASES = 22;
    uint256 internal constant TIME_CASES = 5;
    uint256 internal constant DIGEST_CASES = 8;
    uint256 internal constant NEGATIVE_CASES = 43;

    struct Case {
        address target;
        bytes32 deploymentId;
        bytes4 selector;
        bytes32 escrowId;
        string at;
        bytes32 digest;
    }

    string internal quotes;
    string internal actions;
    ComputeToken internal token;
    GPURegistry internal registry;
    uint256 private _ids;

    function setUp() public {
        quotes = vm.readFile("test/fixtures/c-abi/quote.json");
        actions = vm.readFile("test/fixtures/c-abi/action_digest.json");
        vm.chainId(vm.parseJsonUint(quotes, ".cases[0].domain.chainId"));
        token = new ComputeToken(
            "Test Credit (test only)", "TFXTC", 18, 1_000_000e18, 100e18, 1_000_000e18, _next(), 1 days, GOVERNANCE
        );
        registry = new GPURegistry(_next(), 1 days, GOVERNANCE);
        _grant(address(token), token.FAUCET_MINTER_ROLE(), OPERATOR);
        _grant(address(registry), registry.REGISTRAR_ROLE(), OPERATOR);
    }

    // ---- quote.json: signature cases ----

    /// Every accepted case funds and every rejected case is refused with the error the vector names.
    function test_quote_signature_cases() public {
        JobEscrow.Quote memory valid = _vectorQuote(".cases[0]");
        address target = vm.parseJsonAddress(quotes, ".cases[0].domain.verifyingContract");
        uint64 providerVersion = valid.providerVersion;
        _register(valid.providerRef, valid.payee, providerVersion);
        _mint(valid.payer);

        vm.warp(uint256(valid.expiresAt) - 60);
        JobEscrow escrow = _escrowAt(target, valid.deploymentId, 3600);
        _grant(address(escrow), escrow.QUOTE_SIGNER_ROLE(), _signerAddress());
        vm.prank(valid.payer);
        token.approve(address(escrow), valid.amount);
        assertTrue(escrow.quoteTypeHash() == vm.parseJsonBytes32(quotes, ".meta.quoteTypeHash"), "type hash");

        uint256 rejected;
        uint256 otherDomains;
        for (uint256 i = 1; i < QUOTE_CASES; i++) {
            string memory at = _at(".cases", i);
            JobEscrow.Quote memory quote = _vectorQuote(at);
            bytes memory signature = vm.parseJsonBytes(quotes, string.concat(at, ".signature"));
            // Q-010..Q-013 change the domain and keep the signature. The contract has one domain, so the changed
            // domain is run the other way round: the signer signs the vector's digest for it.
            if (_otherDomain(at)) {
                (uint8 v, bytes32 r, bytes32 s) =
                    vm.sign(_signerKey(), vm.parseJsonBytes32(quotes, string.concat(at, ".digest")));
                signature = abi.encodePacked(r, s, v);
                otherDomains++;
            }
            vm.prank(quote.payer);
            vm.expectRevert(JobEscrow.InvalidQuoteSignature.selector);
            escrow.fund(quote, signature);
            assertTrue(_same(at, ".expect.proposedError", "InvalidQuoteSignature"), "vector error name");
            rejected++;
        }
        assertEq(rejected, 21, "rejected cases");
        assertEq(otherDomains, 4, "domain cases");

        bytes memory accepted = vm.parseJsonBytes(quotes, ".cases[0].signature");
        vm.prank(valid.payer);
        escrow.fund(valid, accepted);
        assertEq(escrow.totalHeld(), valid.amount, "Q-001 funded");
    }

    function _otherDomain(string memory at) private view returns (bool) {
        return vm.parseJsonBytes32(quotes, string.concat(at, ".domainSeparator"))
            != vm.parseJsonBytes32(quotes, ".cases[0].domainSeparator");
    }

    // ---- quote.json: time cases ----

    /// fund, bind and reclaimExpired at the vector's block timestamp. The signature of each quote is made here.
    function test_quote_time_cases() public {
        for (uint256 i = 0; i < TIME_CASES; i++) {
            _timeCase(_at(".stateful", i));
        }
    }

    function _timeCase(string memory at) private {
        uint256 now_ = vm.parseJsonUint(quotes, string.concat(at, ".blockTimestamp"));
        uint64 expiresAt = uint64(vm.parseJsonUint(quotes, string.concat(at, ".expiresAt")));
        uint64 ttl = uint64(vm.parseJsonUint(quotes, string.concat(at, ".maxQuoteTtl")));
        JobEscrow.Quote memory quote = _vectorQuote(".cases[0]");
        quote.expiresAt = expiresAt;
        quote.providerRef = _next();
        quote.providerVersion = 1;
        _register(quote.providerRef, quote.payee, 1);
        _mint(quote.payer);

        JobEscrow escrow = new JobEscrow(address(token), address(registry), quote.deploymentId, ttl, 1 days, GOVERNANCE);
        _grant(address(escrow), escrow.QUOTE_SIGNER_ROLE(), _signerAddress());
        _grant(address(escrow), escrow.BINDER_ROLE(), OPERATOR);
        vm.prank(quote.payer);
        token.approve(address(escrow), 2 * quote.amount);

        // one escrow funded while still valid, for bind and reclaim at the vector's time
        vm.warp(uint256(expiresAt) - 60);
        bytes32 bindId = quote.escrowId = _next();
        _fundSigned(escrow, quote);
        bytes32 reclaimId = quote.escrowId = _next();
        _fundSigned(escrow, quote);

        vm.warp(now_);
        _mint(quote.payer);
        vm.prank(quote.payer);
        token.approve(address(escrow), quote.amount);
        quote.escrowId = _next();
        bytes memory signature = _signature(escrow, quote);
        vm.prank(quote.payer);
        _expectVector(at, ".fund");
        escrow.fund(quote, signature);

        vm.prank(OPERATOR);
        _expectVector(at, ".bind");
        escrow.bind(bindId, _next());

        vm.prank(quote.payer);
        _expectVector(at, ".reclaimExpired");
        escrow.reclaimExpired(reclaimId);
    }

    function _expectVector(string memory at, string memory call_) private {
        if (_same(at, string.concat(call_, ".result"), "accept")) return;
        string memory name = vm.parseJsonString(quotes, string.concat(at, call_, ".proposedError"));
        vm.expectRevert(bytes4(keccak256(bytes(string.concat(name, "()")))));
    }

    // ---- action_digest.json: JobEscrow ----

    function test_AD006_bind() public {
        Case memory c = _case(".cases[5]");
        assertEq(_run(c), c.digest, "AD-006");
    }

    function test_AD007_settle() public {
        Case memory c = _case(".cases[6]");
        assertEq(_run(c), c.digest, "AD-007");
    }

    /// AD-N029..N037: the changed input goes through the real call; the stored digest is the checked value and differs.
    /// AD-N032 and N037 pair a selector with arguments that no function takes, so only check_digests.mjs covers them.
    function test_action_digest_negative_cases_are_executed() public {
        uint256 executed;
        uint256 notExecutable;
        for (uint256 i = 0; i < NEGATIVE_CASES; i++) {
            string memory at = _at(".negativeCases", i);
            if (keccak256(bytes(vm.parseJsonString(actions, string.concat(at, ".contract")))) != keccak256("JobEscrow"))
            {
                continue;
            }
            Case memory c = _case(at);
            Case memory base = _case(_baseCase(vm.parseJsonString(actions, string.concat(at, ".baseCase"))));
            if (c.selector != base.selector) {
                notExecutable++;
                continue;
            }
            uint256 snapshot = vm.snapshotState();
            bytes32 stored = _run(c);
            vm.revertToState(snapshot);
            assertEq(stored, c.digest, "stored digest is not the vector's");
            assertTrue(stored != base.digest, "negative case equals its base");
            executed++;
        }
        assertEq(executed, 7, "executed negative cases");
        assertEq(notExecutable, 2, "selector-only negative cases");
    }

    function _baseCase(string memory id) private view returns (string memory) {
        for (uint256 i = 0; i < DIGEST_CASES; i++) {
            string memory at = _at(".cases", i);
            if (keccak256(bytes(vm.parseJsonString(actions, string.concat(at, ".id")))) == keccak256(bytes(id))) {
                return at;
            }
        }
        revert("base case not found");
    }

    function _case(string memory at) private view returns (Case memory c) {
        c.at = at;
        c.target = vm.parseJsonAddress(actions, string.concat(at, ".target"));
        c.deploymentId = vm.parseJsonBytes32(actions, string.concat(at, ".deploymentId"));
        c.selector = bytes4(vm.parseJsonBytes(actions, string.concat(at, ".selector")));
        c.escrowId = vm.parseJsonBytes32(actions, string.concat(at, ".arguments[0].value"));
        c.digest = vm.parseJsonBytes32(actions, string.concat(at, ".actionDigest"));
    }

    /// Only a settle call takes a second argument; the selector-only cases are never run.
    function _decision(string memory at) private view returns (uint8) {
        return uint8(vm.parseJsonUint(actions, string.concat(at, ".arguments[1].value")));
    }

    /// Funds the case's escrow at its target, then runs the function of the case's selector.
    function _run(Case memory c) private returns (bytes32) {
        address payer = vm.addr(uint256(keccak256("payer")));
        address payee = address(0xBEEF);
        bytes32 ref = _next();
        _register(ref, payee, 1);
        _mint(payer);
        JobEscrow escrow = _escrowAt(c.target, c.deploymentId, 3600);
        _grant(address(escrow), escrow.QUOTE_SIGNER_ROLE(), _signerAddress());
        _grant(address(escrow), escrow.BINDER_ROLE(), OPERATOR);
        _grant(address(escrow), escrow.SETTLEMENT_ROLE(), OPERATOR);
        JobEscrow.Quote memory quote =
            JobEscrow.Quote(c.escrowId, payer, payee, 1e18, uint64(block.timestamp + 60), ref, 1, c.deploymentId);
        vm.prank(payer);
        token.approve(address(escrow), quote.amount);
        _fundSigned(escrow, quote);

        bytes32 actionId = keccak256("action");
        if (c.selector == JobEscrow.bind.selector) {
            vm.prank(OPERATOR);
            escrow.bind(c.escrowId, actionId);
        } else {
            vm.prank(OPERATOR);
            escrow.bind(c.escrowId, keccak256("bind-first"));
            vm.prank(OPERATOR);
            escrow.settle(c.escrowId, _decision(c.at), actionId);
        }
        return escrow.actionDigestOf(actionId);
    }

    // ---- helpers ----

    function _vectorQuote(string memory at) private view returns (JobEscrow.Quote memory q) {
        string memory p = string.concat(at, ".quote.");
        q.escrowId = vm.parseJsonBytes32(quotes, string.concat(p, "escrowId"));
        q.payer = vm.parseJsonAddress(quotes, string.concat(p, "payer"));
        q.payee = vm.parseJsonAddress(quotes, string.concat(p, "payee"));
        q.amount = vm.parseJsonUint(quotes, string.concat(p, "amount"));
        q.expiresAt = uint64(vm.parseJsonUint(quotes, string.concat(p, "expiresAt")));
        q.providerRef = vm.parseJsonBytes32(quotes, string.concat(p, "providerRef"));
        q.providerVersion = uint64(vm.parseJsonUint(quotes, string.concat(p, "providerVersion")));
        q.deploymentId = vm.parseJsonBytes32(quotes, string.concat(p, "deploymentId"));
    }

    function _signerKey() private view returns (uint256) {
        return uint256(vm.parseJsonBytes32(quotes, ".meta.testKeys.quoteSigner.privateKey"));
    }

    function _signerAddress() private view returns (address) {
        return vm.parseJsonAddress(quotes, ".meta.testKeys.quoteSigner.address");
    }

    function _signature(JobEscrow escrow, JobEscrow.Quote memory quote) private view returns (bytes memory) {
        (, string memory name, string memory version, uint256 chain, address at,,) = escrow.eip712Domain();
        bytes32 domain = keccak256(
            abi.encode(
                keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"),
                keccak256(bytes(name)),
                keccak256(bytes(version)),
                chain,
                at
            )
        );
        bytes32 structHash = keccak256(abi.encode(escrow.quoteTypeHash(), quote));
        (uint8 v, bytes32 r, bytes32 s) =
            vm.sign(_signerKey(), keccak256(abi.encodePacked(hex"1901", domain, structHash)));
        return abi.encodePacked(r, s, v);
    }

    function _fundSigned(JobEscrow escrow, JobEscrow.Quote memory quote) private {
        bytes memory signature = _signature(escrow, quote);
        vm.prank(quote.payer);
        escrow.fund(quote, signature);
    }

    /// Runs the constructor at `target`, so that its storage and `address(this)` are those of `target`.
    function _escrowAt(address target, bytes32 id, uint64 ttl) private returns (JobEscrow) {
        bytes memory arguments = abi.encode(address(token), address(registry), id, ttl, uint48(1 days), GOVERNANCE);
        vm.etch(target, abi.encodePacked(type(JobEscrow).creationCode, arguments));
        (bool ok, bytes memory runtime) = target.call("");
        require(ok, "constructor failed");
        vm.etch(target, runtime);
        return JobEscrow(target);
    }

    function _grant(address target, bytes32 role, address account) private {
        vm.prank(GOVERNANCE);
        ComputeToken(target).grantRole(role, account);
    }

    function _register(bytes32 ref, address wallet, uint64 version) private {
        vm.prank(OPERATOR);
        registry.registerProvider(ref, wallet, _next());
        for (uint64 v = 1; v < version; v++) {
            vm.prank(OPERATOR);
            registry.updateProvider(ref, wallet, v, _next());
        }
    }

    function _mint(address to) private {
        uint64 epoch = uint64(block.timestamp / 1 days);
        vm.prank(OPERATOR);
        token.mintClaim(_next(), to, epoch, uint64((epoch + 1) * 1 days));
    }

    function _next() private returns (bytes32) {
        return keccak256(abi.encode("vector-id", ++_ids));
    }

    function _at(string memory array, uint256 index) private pure returns (string memory) {
        return string.concat(array, "[", vm.toString(index), "]");
    }

    function _same(string memory at, string memory key, string memory expected) private view returns (bool) {
        return keccak256(bytes(vm.parseJsonString(quotes, string.concat(at, key)))) == keccak256(bytes(expected));
    }
}
