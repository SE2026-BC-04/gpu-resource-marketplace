// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {ComputeToken} from "../src/ComputeToken.sol";
import {GPURegistry} from "../src/GPURegistry.sol";
import {BaseTest} from "./utils/BaseTest.sol";

/// Executed action digest mutations. Each test runs the base call of a C-ABI vector on the real contract, rolls the
/// chain state back, runs the call with one input changed, and reads both digests with `actionDigestOf`. The mutated
/// digest must differ from the base one and equal the value that tools/check_digests.mjs recomputes from the raw
/// inputs (CI runs it over the same files). No mutated call is expected to revert.
///
/// Not executable, so covered by the checker only: AD-N006, AD-N011 and AD-N022 pair a selector with the arguments of
/// another function that no function takes.
contract ActionDigestMutationsTest is BaseTest {
    address internal constant GOVERNANCE = address(0xA11CE);
    address internal constant OPERATOR = address(0x0B0B);
    bytes32 internal constant ACTION_ID = keccak256("id");

    string internal vectors;
    string internal mutations;

    function setUp() public {
        vectors = vm.readFile("test/fixtures/c-abi/action_digest.json");
        mutations = vm.readFile("test/fixtures/mutations.json");
    }

    function test_mutation_deploymentId() public {
        _mutation(3, "AD-N004", "deploymentId");
        _mutation(8, "AD-N009", "deploymentId");
        _mutation(14, "AD-N015", "deploymentId");
        _mutation(19, "AD-N020", "deploymentId");
        _mutation(25, "AD-N026", "deploymentId");
    }

    function test_mutation_target() public {
        _mutation(4, "AD-N005", "target");
        _mutation(9, "AD-N010", "target");
        _mutation(15, "AD-N016", "target");
        _mutation(20, "AD-N021", "target");
        _mutation(26, "AD-N027", "target");
    }

    /// `updateProvider` and `reactivateProvider` take the same arguments, so only the selector separates them.
    function test_mutation_selector() public {
        _mutation(16, "AD-N017", "selector");
        _mutation(27, "AD-N028", "selector");
    }

    function test_mutation_recipient() public {
        _mutation(0, "AD-N001", "argument recipient");
    }

    function test_mutation_expiresAt() public {
        _mutation(2, "AD-N003", "argument expiresAt");
    }

    function test_mutation_ref() public {
        _mutation(6, "AD-N007", "argument ref");
        _mutation(11, "AD-N012", "argument ref");
        _mutation(17, "AD-N018", "argument ref");
        _mutation(22, "AD-N023", "argument ref");
    }

    function test_mutation_wallet() public {
        _mutation(7, "AD-N008", "argument wallet");
        _mutation(12, "AD-N013", "argument wallet");
        _mutation(23, "AD-N024", "argument wallet");
    }

    function test_mutation_expectedVersion() public {
        _mutation(13, "AD-N014", "argument expectedVersion");
        _mutation(18, "AD-N019", "argument expectedVersion");
        _mutation(24, "AD-N025", "argument expectedVersion");
    }

    /// `expiresAt` must lie inside the claim epoch, so the mutated call moves both. The control digest is the one of
    /// the new `expiresAt` with the old epoch: the stored digest differs from it, so the epoch is hashed.
    function test_mutation_claimEpoch() public {
        string memory at = ".cases[0]";
        assertString(mutations, string.concat(at, ".id"), "AD-M001");
        assertString(mutations, string.concat(at, ".changed"), "argument claimEpoch");

        uint256 snapshot = vm.snapshotState();
        bytes32 base = _execute(vectors, ".cases[0]");
        assertEq(base, _digestAt(vectors, ".cases[0]"), "base");
        assertTrue(vm.revertToState(snapshot), "revert");

        bytes32 mutated = _execute(mutations, at);
        assertEq(mutated, _digestAt(mutations, at), "AD-M001: not the checker's digest");
        assertTrue(mutated != base, "AD-M001: equals the base digest");
        bytes32 control = vm.parseJsonBytes32(mutations, string.concat(at, ".controlActionDigest"));
        assertTrue(mutated != control, "AD-M001: the epoch is not hashed");
    }

    function _mutation(uint256 index, string memory id, string memory changed) internal {
        string memory at = string.concat(".negativeCases[", vm.toString(index), "]");
        assertString(vectors, string.concat(at, ".id"), id);
        assertString(vectors, string.concat(at, ".changed"), changed);
        string memory baseAt = _positive(vm.parseJsonString(vectors, string.concat(at, ".baseCase")));

        uint256 snapshot = vm.snapshotState();
        bytes32 base = _execute(vectors, baseAt);
        assertEq(base, _digestAt(vectors, baseAt), string.concat(id, ": base"));
        assertTrue(vm.revertToState(snapshot), "revert");

        bytes32 mutated = _execute(vectors, at);
        assertEq(mutated, _digestAt(vectors, at), string.concat(id, ": not the checker's digest"));
        assertTrue(mutated != base, string.concat(id, ": equals the base digest"));
        assertTrue(vm.revertToState(snapshot), "revert");
    }

    /// Deploys the contract of a case at its target with its deploymentId, runs the function that its selector names
    /// with its arguments, and returns the stored digest.
    function _execute(string memory json, string memory at) internal returns (bytes32) {
        bytes4 selector = bytes4(vm.parseJsonBytes(json, string.concat(at, ".selector")));
        if (selector == ComputeToken.mintClaim.selector) return _mintClaim(json, at);

        GPURegistry registry = _registryAt(json, at);
        bytes32 ref = vm.parseJsonBytes32(json, _argument(at, 0));
        if (selector == GPURegistry.registerProvider.selector) {
            address wallet = vm.parseJsonAddress(json, _argument(at, 1));
            vm.prank(OPERATOR);
            registry.registerProvider(ref, wallet, ACTION_ID);
        } else if (selector == GPURegistry.updateProvider.selector) {
            address wallet = vm.parseJsonAddress(json, _argument(at, 1));
            uint64 version = uint64(vm.parseJsonUint(json, _argument(at, 2)));
            _activeAtVersion(registry, ref, version);
            vm.prank(OPERATOR);
            registry.updateProvider(ref, wallet, version, ACTION_ID);
        } else if (selector == GPURegistry.deactivateProvider.selector) {
            uint64 version = uint64(vm.parseJsonUint(json, _argument(at, 1)));
            _activeAtVersion(registry, ref, version);
            vm.prank(OPERATOR);
            registry.deactivateProvider(ref, version, ACTION_ID);
        } else if (selector == GPURegistry.reactivateProvider.selector) {
            address wallet = vm.parseJsonAddress(json, _argument(at, 1));
            uint64 version = uint64(vm.parseJsonUint(json, _argument(at, 2)));
            _activeAtVersion(registry, ref, version - 1);
            vm.prank(OPERATOR);
            registry.deactivateProvider(ref, version - 1, keccak256("setup deactivate"));
            vm.prank(OPERATOR);
            registry.reactivateProvider(ref, wallet, version, ACTION_ID);
        } else {
            revert("unknown selector");
        }
        return registry.actionDigestOf(ACTION_ID);
    }

    /// Mints at the first second of the claim epoch.
    function _mintClaim(string memory json, string memory at) internal returns (bytes32) {
        address recipient = vm.parseJsonAddress(json, _argument(at, 0));
        uint64 epoch = uint64(vm.parseJsonUint(json, _argument(at, 1)));
        uint64 expiresAt = uint64(vm.parseJsonUint(json, _argument(at, 2)));
        ComputeToken token = _tokenAt(json, at);
        vm.warp(uint256(epoch) * 1 days);
        vm.prank(OPERATOR);
        token.mintClaim(ACTION_ID, recipient, epoch, expiresAt);
        return token.actionDigestOf(ACTION_ID);
    }

    /// Registers `ref` and updates it until it is active at `version`.
    function _activeAtVersion(GPURegistry registry, bytes32 ref, uint64 version) internal {
        vm.prank(OPERATOR);
        registry.registerProvider(ref, OPERATOR, keccak256("setup register"));
        for (uint64 v = 1; v < version; v++) {
            vm.prank(OPERATOR);
            registry.updateProvider(ref, OPERATOR, v, keccak256(abi.encode("setup update", v)));
        }
    }

    function _tokenAt(string memory json, string memory at) internal returns (ComputeToken token) {
        address target = vm.parseJsonAddress(json, string.concat(at, ".target"));
        bytes32 id = vm.parseJsonBytes32(json, string.concat(at, ".deploymentId"));
        bytes memory arguments = abi.encode(
            "Test Credit (test only)", "TFXTC", uint8(18), 1_000e18, 100e18, 300e18, id, uint48(1 days), GOVERNANCE
        );
        _deployAt(target, abi.encodePacked(type(ComputeToken).creationCode, arguments));
        token = ComputeToken(target);
        assertEq(token.deploymentId(), id, "deploymentId");
        bytes32 role = token.FAUCET_MINTER_ROLE();
        vm.prank(GOVERNANCE);
        token.grantRole(role, OPERATOR);
    }

    function _registryAt(string memory json, string memory at) internal returns (GPURegistry registry) {
        address target = vm.parseJsonAddress(json, string.concat(at, ".target"));
        bytes32 id = vm.parseJsonBytes32(json, string.concat(at, ".deploymentId"));
        _deployAt(target, abi.encodePacked(type(GPURegistry).creationCode, abi.encode(id, uint48(1 days), GOVERNANCE)));
        registry = GPURegistry(target);
        assertEq(registry.deploymentId(), id, "deploymentId");
        bytes32 role = registry.REGISTRAR_ROLE();
        vm.prank(GOVERNANCE);
        registry.grantRole(role, OPERATOR);
    }

    /// Runs the constructor at `target`, so that its storage and `address(this)` are those of `target`.
    function _deployAt(address target, bytes memory initCode) internal {
        vm.etch(target, initCode);
        (bool ok, bytes memory runtime) = target.call("");
        require(ok, "constructor failed");
        vm.etch(target, runtime);
    }

    function _positive(string memory id) internal view returns (string memory) {
        for (uint256 i = 0; i < 5; i++) {
            string memory at = string.concat(".cases[", vm.toString(i), "]");
            if (keccak256(bytes(vm.parseJsonString(vectors, string.concat(at, ".id")))) == keccak256(bytes(id))) {
                return at;
            }
        }
        revert("unknown base case");
    }

    function _argument(string memory at, uint256 index) internal pure returns (string memory) {
        return string.concat(at, ".arguments[", vm.toString(index), "].value");
    }

    function _digestAt(string memory json, string memory at) internal pure returns (bytes32) {
        return vm.parseJsonBytes32(json, string.concat(at, ".actionDigest"));
    }

    function assertString(string memory json, string memory key, string memory expected) internal pure {
        assertTrue(keccak256(bytes(vm.parseJsonString(json, key))) == keccak256(bytes(expected)), expected);
    }
}
