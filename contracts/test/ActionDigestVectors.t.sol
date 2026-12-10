// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {ComputeToken} from "../src/ComputeToken.sol";
import {GPURegistry} from "../src/GPURegistry.sol";
import {BaseTest} from "./utils/BaseTest.sol";

/// Exposes the internal digest, only for the one vector that no real call can reproduce (AD-001).
contract ComputeTokenDigestHarness is ComputeToken {
    constructor(bytes32 deploymentId_, address governance)
        ComputeToken(
            "Test Credit (test only)", "TFXTC", 18, 1_000e18, 100e18, 300e18, deploymentId_, 1 days, governance
        )
    {}

    function mintClaimDigest(address recipient, uint64 claimEpoch, uint64 expiresAt) external view returns (bytes32) {
        return _mintClaimDigest(recipient, claimEpoch, expiresAt);
    }
}

/// Golden vectors of C-ABI vectors/action_digest.json (copy in fixtures/c-abi, PR #198 at f51d3b6).
/// Each contract is built at the vector's target address with the vector's deploymentId.
contract ActionDigestVectorsTest is BaseTest {
    address internal constant GOVERNANCE = address(0xA11CE);
    address internal constant OPERATOR = address(0x0B0B);
    uint256 internal constant NEGATIVE_CASES = 43;

    string internal json;

    function setUp() public {
        json = vm.readFile("test/fixtures/c-abi/action_digest.json");
    }

    /// AD-001 has expiresAt == claimEpoch * 86400, so no block satisfies both "current epoch" and "not expired".
    /// The digest function is therefore compared directly.
    function test_AD001_mintClaim_digest() public {
        ComputeTokenDigestHarness token = _tokenAt(".cases[0]");
        (address recipient, uint64 epoch, uint64 expiresAt) = _claimArguments(".cases[0]");
        assertEq(token.mintClaimDigest(recipient, epoch, expiresAt), _expected(".cases[0]"), "AD-001");
    }

    /// The nearest executable form of AD-001: the same call with expiresAt one second later, through mintClaim and
    /// actionDigestOf, against the vector's preimage with that one word changed.
    function test_AD001_mintClaim_call_with_expiry_moved_one_second() public {
        ComputeTokenDigestHarness token = _tokenAt(".cases[0]");
        (address recipient, uint64 epoch, uint64 expiresAt) = _claimArguments(".cases[0]");
        bytes memory preimage = vm.parseJsonBytes(json, ".cases[0].preimage");
        assertEq(keccak256(preimage), _expected(".cases[0]"), "preimage");
        preimage[preimage.length - 1] = bytes1(uint8(preimage[preimage.length - 1]) + 1);

        bytes32 role = token.FAUCET_MINTER_ROLE();
        vm.prank(GOVERNANCE);
        token.grantRole(role, OPERATOR);
        vm.warp(uint256(epoch) * 1 days);
        vm.prank(OPERATOR);
        token.mintClaim(keccak256("claim"), recipient, epoch, expiresAt + 1);
        assertEq(token.actionDigestOf(keccak256("claim")), keccak256(preimage), "AD-001 moved");
    }

    function test_AD002_registerProvider() public {
        GPURegistry registry = _registryAt(".cases[1]");
        vm.prank(OPERATOR);
        registry.registerProvider(_ref(".cases[1]"), _wallet(".cases[1]"), keccak256("id"));
        assertEq(registry.actionDigestOf(keccak256("id")), _expected(".cases[1]"), "AD-002");
    }

    function test_AD003_updateProvider() public {
        GPURegistry registry = _registryAt(".cases[2]");
        bytes32 ref = _ref(".cases[2]");
        address wallet = _wallet(".cases[2]");
        uint64 version = uint64(vm.parseJsonUint(json, ".cases[2].arguments[2].value"));
        assertEq(uint256(version), 3, "setup assumes version 3");
        vm.prank(OPERATOR);
        registry.registerProvider(ref, wallet, keccak256("s1"));
        vm.prank(OPERATOR);
        registry.updateProvider(ref, wallet, 1, keccak256("s2"));
        vm.prank(OPERATOR);
        registry.updateProvider(ref, wallet, 2, keccak256("s3"));
        vm.prank(OPERATOR);
        registry.updateProvider(ref, wallet, version, keccak256("id"));
        assertEq(registry.actionDigestOf(keccak256("id")), _expected(".cases[2]"), "AD-003");
    }

    function test_AD004_deactivateProvider() public {
        GPURegistry registry = _registryAt(".cases[3]");
        bytes32 ref = _ref(".cases[3]");
        uint64 version = uint64(vm.parseJsonUint(json, ".cases[3].arguments[1].value"));
        assertEq(uint256(version), 3, "setup assumes version 3");
        vm.prank(OPERATOR);
        registry.registerProvider(ref, OPERATOR, keccak256("s1"));
        vm.prank(OPERATOR);
        registry.updateProvider(ref, OPERATOR, 1, keccak256("s2"));
        vm.prank(OPERATOR);
        registry.updateProvider(ref, OPERATOR, 2, keccak256("s3"));
        vm.prank(OPERATOR);
        registry.deactivateProvider(ref, version, keccak256("id"));
        assertEq(registry.actionDigestOf(keccak256("id")), _expected(".cases[3]"), "AD-004");
    }

    function test_AD005_reactivateProvider() public {
        GPURegistry registry = _registryAt(".cases[4]");
        bytes32 ref = _ref(".cases[4]");
        address wallet = _wallet(".cases[4]");
        uint64 version = uint64(vm.parseJsonUint(json, ".cases[4].arguments[2].value"));
        assertEq(uint256(version), 3, "setup assumes version 3");
        vm.prank(OPERATOR);
        registry.registerProvider(ref, wallet, keccak256("s1"));
        vm.prank(OPERATOR);
        registry.updateProvider(ref, wallet, 1, keccak256("s2"));
        vm.prank(OPERATOR);
        registry.deactivateProvider(ref, 2, keccak256("s3"));
        vm.prank(OPERATOR);
        registry.reactivateProvider(ref, wallet, version, keccak256("id"));
        assertEq(registry.actionDigestOf(keccak256("id")), _expected(".cases[4]"), "AD-005");
    }

    /// Every negative case of these two contracts must differ from the digest of its base case.
    function test_negative_cases_differ_from_their_base() public view {
        uint256 checked;
        for (uint256 i = 0; i < NEGATIVE_CASES; i++) {
            string memory at = string.concat(".negativeCases[", vm.toString(i), "]");
            bytes32 name = keccak256(bytes(vm.parseJsonString(json, string.concat(at, ".contract"))));
            if (name != keccak256("ComputeToken") && name != keccak256("GPURegistry")) continue;
            bytes32 base = keccak256(bytes(vm.parseJsonString(json, string.concat(at, ".baseCase"))));
            for (uint256 j = 0; j < 5; j++) {
                string memory positive = string.concat(".cases[", vm.toString(j), "]");
                if (keccak256(bytes(vm.parseJsonString(json, string.concat(positive, ".id")))) != base) continue;
                assertTrue(_expected(at) != _expected(positive), "negative case equals its base");
                checked++;
            }
        }
        assertEq(checked, 28, "negative cases checked");
    }

    function _expected(string memory at) internal view returns (bytes32) {
        return vm.parseJsonBytes32(json, string.concat(at, ".actionDigest"));
    }

    function _claimArguments(string memory at) internal view returns (address, uint64, uint64) {
        return (
            vm.parseJsonAddress(json, string.concat(at, ".arguments[0].value")),
            uint64(vm.parseJsonUint(json, string.concat(at, ".arguments[1].value"))),
            uint64(vm.parseJsonUint(json, string.concat(at, ".arguments[2].value")))
        );
    }

    function _ref(string memory at) internal view returns (bytes32) {
        return vm.parseJsonBytes32(json, string.concat(at, ".arguments[0].value"));
    }

    function _wallet(string memory at) internal view returns (address) {
        return vm.parseJsonAddress(json, string.concat(at, ".arguments[1].value"));
    }

    function _tokenAt(string memory at) internal returns (ComputeTokenDigestHarness) {
        address target = vm.parseJsonAddress(json, string.concat(at, ".target"));
        bytes32 id = vm.parseJsonBytes32(json, string.concat(at, ".deploymentId"));
        _deployAt(target, abi.encodePacked(type(ComputeTokenDigestHarness).creationCode, abi.encode(id, GOVERNANCE)));
        return ComputeTokenDigestHarness(target);
    }

    function _registryAt(string memory at) internal returns (GPURegistry registry) {
        address target = vm.parseJsonAddress(json, string.concat(at, ".target"));
        bytes32 id = vm.parseJsonBytes32(json, string.concat(at, ".deploymentId"));
        _deployAt(target, abi.encodePacked(type(GPURegistry).creationCode, abi.encode(id, uint48(1 days), GOVERNANCE)));
        registry = GPURegistry(target);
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
}
