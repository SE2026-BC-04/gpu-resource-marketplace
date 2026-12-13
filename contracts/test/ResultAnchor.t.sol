// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {IAccessControl} from "@openzeppelin/contracts/access/IAccessControl.sol";
import {
    IAccessControlDefaultAdminRules
} from "@openzeppelin/contracts/access/extensions/IAccessControlDefaultAdminRules.sol";

import {ResultAnchor} from "../src/ResultAnchor.sol";
import {BaseTest} from "./utils/BaseTest.sol";

abstract contract ResultAnchorFixture is BaseTest {
    // TEST VALUES ONLY. None of these is a release parameter.
    bytes32 internal constant TEST_DEPLOYMENT_ID = keccak256("test deployment");
    uint48 internal constant TEST_ADMIN_DELAY = 1 days;

    address internal constant GOVERNANCE = address(0xA11CE);
    address internal constant PUBLISHER = address(0x3333A);
    address internal constant STRANGER = address(0xBAD);
    bytes32 internal constant ANCHOR = keccak256("anchor-id");
    bytes32 internal constant COMMITMENT = keccak256("commitment");
    bytes32 internal constant COMMITMENT_2 = keccak256("another commitment");

    ResultAnchor internal anchor;
    bytes32 internal publisherRole;

    function setUp() public virtual {
        anchor = new ResultAnchor(TEST_DEPLOYMENT_ID, TEST_ADMIN_DELAY, GOVERNANCE);
        publisherRole = anchor.ANCHOR_PUBLISHER_ROLE();
        vm.prank(GOVERNANCE);
        anchor.grantRole(publisherRole, PUBLISHER);
    }

    /// SIGNING.md section 8, written out independently of the contract.
    function _digest(ResultAnchor target, bytes32 anchorId, bytes32 commitment, uint16 schemeVersion)
        internal
        view
        returns (bytes32)
    {
        return keccak256(
            abi.encode(
                keccak256("FOXISM:ACTION:V1"),
                target.deploymentId(),
                address(target),
                bytes4(keccak256("publish(bytes32,bytes32,uint16,bytes32)")),
                anchorId,
                commitment,
                schemeVersion
            )
        );
    }

    function _publish(bytes32 anchorId, bytes32 commitment, uint16 schemeVersion, bytes32 actionId) internal {
        vm.prank(PUBLISHER);
        anchor.publish(anchorId, commitment, schemeVersion, actionId);
    }

    function _expectAnchor(bytes32 anchorId, bytes32 commitment, uint16 schemeVersion) internal view {
        (bytes32 c, uint16 v) = anchor.getAnchor(anchorId);
        assertEq(c, commitment, "commitment");
        assertEq(uint256(v), schemeVersion, "schemeVersion");
    }

    function _denied(address caller) internal view returns (bytes memory) {
        return abi.encodeWithSelector(IAccessControl.AccessControlUnauthorizedAccount.selector, caller, publisherRole);
    }
}

contract ResultAnchorTest is ResultAnchorFixture {
    function test_constructor_configuration() public view {
        assertEq(anchor.deploymentId(), TEST_DEPLOYMENT_ID, "deploymentId");
        assertEq(anchor.defaultAdmin(), GOVERNANCE, "governance");
        assertEq(uint256(anchor.defaultAdminDelay()), TEST_ADMIN_DELAY, "delay");
        assertEq(publisherRole, keccak256("ANCHOR_PUBLISHER_ROLE"), "role id");
        assertEq(anchor.getRoleAdmin(publisherRole), bytes32(0), "role admin");
        assertEq(uint256(anchor.supportedSchemeVersion()), 1, "scheme");
        assertTrue(!anchor.hasRole(publisherRole, GOVERNANCE), "governance holds no service role");
        assertTrue(!anchor.hasRole(publisherRole, address(this)), "deployer holds no service role");
        assertTrue(!anchor.hasRole(bytes32(0), address(this)), "deployer holds no admin role");
    }

    function test_constructor_grants_no_publisher() public {
        ResultAnchor fresh = new ResultAnchor(TEST_DEPLOYMENT_ID, TEST_ADMIN_DELAY, GOVERNANCE);
        vm.expectRevert(_denied(GOVERNANCE));
        vm.prank(GOVERNANCE);
        fresh.publish(ANCHOR, COMMITMENT, 1, keccak256("a1"));
    }

    function test_constructor_refuses_zero_values() public {
        vm.expectRevert(ResultAnchor.ZeroValue.selector);
        new ResultAnchor(bytes32(0), TEST_ADMIN_DELAY, GOVERNANCE);
        vm.expectRevert(
            abi.encodeWithSelector(
                IAccessControlDefaultAdminRules.AccessControlInvalidDefaultAdmin.selector, address(0)
            )
        );
        new ResultAnchor(TEST_DEPLOYMENT_ID, TEST_ADMIN_DELAY, address(0));
    }

    function test_unknown_record_does_not_revert() public view {
        _expectAnchor(keccak256("never"), bytes32(0), 0);
        assertEq(anchor.actionDigestOf(keccak256("never")), bytes32(0), "digest");
    }

    function test_publish_stores_once_and_emits_the_digest() public {
        bytes32 id = keccak256("a1");
        bytes32 expected = _digest(anchor, ANCHOR, COMMITMENT, 1);
        vm.expectEmit(address(anchor));
        emit ResultAnchor.ResultAnchored(ANCHOR, COMMITMENT, 1, id, expected);
        _publish(ANCHOR, COMMITMENT, 1, id);
        _expectAnchor(ANCHOR, COMMITMENT, 1);
        assertEq(anchor.actionDigestOf(id), expected, "digest");
    }

    /// INV-09: the same values again are not a silent success, and a different value never replaces the first one.
    function test_recorded_anchor_is_never_overwritten() public {
        _publish(ANCHOR, COMMITMENT, 1, keccak256("a1"));
        vm.expectRevert(ResultAnchor.AnchorConflict.selector);
        _publish(ANCHOR, COMMITMENT, 1, keccak256("a2"));
        vm.expectRevert(ResultAnchor.AnchorConflict.selector);
        _publish(ANCHOR, COMMITMENT_2, 1, keccak256("a3"));
        _expectAnchor(ANCHOR, COMMITMENT, 1);
        assertEq(anchor.actionDigestOf(keccak256("a2")), bytes32(0), "a2 not consumed");
        assertEq(anchor.actionDigestOf(keccak256("a3")), bytes32(0), "a3 not consumed");
    }

    /// INV-15: a used action ID is refused with the same or with other arguments, before any other condition.
    function test_used_action_id_is_refused() public {
        bytes32 id = keccak256("a1");
        _publish(ANCHOR, COMMITMENT, 1, id);
        bytes32 digest = anchor.actionDigestOf(id);

        vm.expectRevert(ResultAnchor.ActionIdUsed.selector);
        _publish(ANCHOR, COMMITMENT, 1, id);
        vm.expectRevert(ResultAnchor.ActionIdUsed.selector);
        _publish(keccak256("other"), COMMITMENT_2, 1, id);
        vm.expectRevert(ResultAnchor.ActionIdUsed.selector);
        _publish(bytes32(0), bytes32(0), 0, id);

        assertEq(anchor.actionDigestOf(id), digest, "digest unchanged");
        _expectAnchor(keccak256("other"), bytes32(0), 0);
    }

    function test_zero_values_are_refused() public {
        vm.expectRevert(ResultAnchor.ZeroValue.selector);
        _publish(ANCHOR, COMMITMENT, 1, bytes32(0));
        vm.expectRevert(ResultAnchor.ZeroValue.selector);
        _publish(bytes32(0), COMMITMENT, 1, keccak256("a1"));
        vm.expectRevert(ResultAnchor.ZeroValue.selector);
        _publish(ANCHOR, bytes32(0), 1, keccak256("a1"));
        _expectAnchor(ANCHOR, bytes32(0), 0);
        assertEq(anchor.actionDigestOf(keccak256("a1")), bytes32(0), "not consumed");
    }

    function test_unsupported_scheme_is_refused() public {
        vm.expectRevert(ResultAnchor.UnsupportedScheme.selector);
        _publish(ANCHOR, COMMITMENT, 0, keccak256("a1"));
        vm.expectRevert(ResultAnchor.UnsupportedScheme.selector);
        _publish(ANCHOR, COMMITMENT, 2, keccak256("a1"));
        _expectAnchor(ANCHOR, bytes32(0), 0);
        _publish(ANCHOR, COMMITMENT, 1, keccak256("a1"));
    }

    /// INV-10
    function test_only_publisher_can_publish() public {
        address[3] memory others = [GOVERNANCE, STRANGER, address(this)];
        for (uint256 i = 0; i < others.length; i++) {
            vm.expectRevert(_denied(others[i]));
            vm.prank(others[i]);
            anchor.publish(ANCHOR, COMMITMENT, 1, keccak256("a1"));
        }
        _expectAnchor(ANCHOR, bytes32(0), 0);
        assertEq(anchor.actionDigestOf(keccak256("a1")), bytes32(0), "not consumed");
    }

    /// The role is checked before the arguments.
    function test_unauthorized_caller_learns_nothing_from_bad_arguments() public {
        vm.expectRevert(_denied(STRANGER));
        vm.prank(STRANGER);
        anchor.publish(bytes32(0), bytes32(0), 0, bytes32(0));
    }

    function test_publisher_cannot_grant_roles() public {
        bytes memory denied =
            abi.encodeWithSelector(IAccessControl.AccessControlUnauthorizedAccount.selector, PUBLISHER, bytes32(0));
        vm.expectRevert(denied);
        vm.prank(PUBLISHER);
        anchor.grantRole(publisherRole, STRANGER);
        assertTrue(!anchor.hasRole(publisherRole, STRANGER), "no role");
    }

    function test_revoke_is_immediate_and_recorded_values_stay() public {
        _publish(ANCHOR, COMMITMENT, 1, keccak256("a1"));
        vm.prank(GOVERNANCE);
        anchor.revokeRole(publisherRole, PUBLISHER);
        vm.expectRevert(_denied(PUBLISHER));
        _publish(keccak256("next"), COMMITMENT, 1, keccak256("a2"));
        _expectAnchor(ANCHOR, COMMITMENT, 1);
    }

    function test_default_admin_cannot_be_granted_directly() public {
        vm.expectRevert(IAccessControlDefaultAdminRules.AccessControlEnforcedDefaultAdminRules.selector);
        vm.prank(GOVERNANCE);
        anchor.grantRole(bytes32(0), STRANGER);
    }

    function test_admin_handover_is_delayed() public {
        vm.prank(GOVERNANCE);
        anchor.beginDefaultAdminTransfer(STRANGER);
        (, uint48 schedule) = anchor.pendingDefaultAdmin();

        vm.expectRevert(
            abi.encodeWithSelector(
                IAccessControlDefaultAdminRules.AccessControlEnforcedDefaultAdminDelay.selector, schedule
            )
        );
        vm.prank(STRANGER);
        anchor.acceptDefaultAdminTransfer();

        vm.warp(uint256(schedule) + 1);
        vm.prank(STRANGER);
        anchor.acceptDefaultAdminTransfer();
        assertEq(anchor.defaultAdmin(), STRANGER, "admin");
    }

    function test_holds_no_value() public {
        assertTrue(address(this).balance >= 3, "test contract is funded");
        (bool plain,) = address(anchor).call{value: 1}("");
        assertTrue(!plain, "no receive");
        (bool unknown,) = address(anchor).call{value: 1}(abi.encodeWithSignature("withdraw()"));
        assertTrue(!unknown, "no fallback");

        vm.prank(GOVERNANCE);
        anchor.grantRole(publisherRole, address(this));
        (bool paid,) = address(anchor).call{value: 1}(
            abi.encodeCall(ResultAnchor.publish, (ANCHOR, COMMITMENT, 1, keccak256("a1")))
        );
        assertTrue(!paid, "publish is not payable");
        assertEq(address(anchor).balance, 0, "balance");
        _expectAnchor(ANCHOR, bytes32(0), 0);
    }

    /// The action ID scope is one contract of one deployment.
    function test_action_id_is_scoped_to_the_contract() public {
        ResultAnchor other = new ResultAnchor(keccak256("other deployment"), TEST_ADMIN_DELAY, GOVERNANCE);
        vm.prank(GOVERNANCE);
        other.grantRole(publisherRole, PUBLISHER);

        bytes32 id = keccak256("a1");
        _publish(ANCHOR, COMMITMENT, 1, id);
        vm.prank(PUBLISHER);
        other.publish(ANCHOR, COMMITMENT, 1, id);
        assertEq(other.actionDigestOf(id), _digest(other, ANCHOR, COMMITMENT, 1), "digest");
        assertTrue(other.actionDigestOf(id) != anchor.actionDigestOf(id), "deployments differ");
    }

    function testFuzz_publish_binds_arguments(bytes32 anchorId, bytes32 commitment, bytes32 actionId) public {
        if (anchorId == bytes32(0) || commitment == bytes32(0) || actionId == bytes32(0)) return;
        _publish(anchorId, commitment, 1, actionId);
        _expectAnchor(anchorId, commitment, 1);
        assertEq(anchor.actionDigestOf(actionId), _digest(anchor, anchorId, commitment, 1), "digest");
    }

    function testFuzz_other_scheme_is_refused(uint16 schemeVersion) public {
        if (schemeVersion == 1) return;
        vm.expectRevert(ResultAnchor.UnsupportedScheme.selector);
        _publish(ANCHOR, COMMITMENT, schemeVersion, keccak256("a1"));
        _expectAnchor(ANCHOR, bytes32(0), 0);
    }

    function testFuzz_second_publish_of_an_anchor_is_refused(bytes32 commitment, bytes32 actionId) public {
        bytes32 first = keccak256("a1");
        if (commitment == bytes32(0) || actionId == bytes32(0) || actionId == first) return;
        _publish(ANCHOR, COMMITMENT, 1, first);
        vm.expectRevert(ResultAnchor.AnchorConflict.selector);
        _publish(ANCHOR, commitment, 1, actionId);
        _expectAnchor(ANCHOR, COMMITMENT, 1);
    }

    function testFuzz_replay_is_refused(bytes32 anchorId, bytes32 commitment, uint16 schemeVersion) public {
        bytes32 id = keccak256("a1");
        _publish(ANCHOR, COMMITMENT, 1, id);
        bytes32 digest = anchor.actionDigestOf(id);
        vm.expectRevert(ResultAnchor.ActionIdUsed.selector);
        _publish(anchorId, commitment, schemeVersion, id);
        assertEq(anchor.actionDigestOf(id), digest, "digest unchanged");
    }

    function testFuzz_unauthorized_caller_has_no_effect(address caller, bytes32 anchorId, bytes32 actionId) public {
        if (caller == PUBLISHER) return;
        vm.expectRevert(_denied(caller));
        vm.prank(caller);
        anchor.publish(anchorId, COMMITMENT, 1, actionId);
        _expectAnchor(anchorId, bytes32(0), 0);
        assertEq(anchor.actionDigestOf(actionId), bytes32(0), "not consumed");
    }

    function testFuzz_unknown_record(bytes32 anchorId) public view {
        _expectAnchor(anchorId, bytes32(0), 0);
    }
}

/// Golden vector AD-008 and its executable mutations of C-ABI vectors/action_digest.json. Each contract is built at
/// the vector's target address with the vector's deploymentId. AD-N040 (scheme version 2, refused by the contract) and
/// AD-N043 (a selector the contract does not have) cannot be executed; tools/check_digests.mjs covers them.
contract ResultAnchorVectorsTest is BaseTest {
    address internal constant GOVERNANCE = address(0xA11CE);
    address internal constant OPERATOR = address(0x0B0B);
    bytes32 internal constant ACTION_ID = keccak256("id");

    string internal json;

    function setUp() public {
        json = vm.readFile("test/fixtures/c-abi/action_digest.json");
    }

    function test_AD008_publish() public {
        assertEq(_run(".cases[7]", "AD-008"), _expected(".cases[7]"), "AD-008");
    }

    function test_AD008_mutation_anchorId() public {
        _mutation(37, "AD-N038");
    }

    function test_AD008_mutation_commitment() public {
        _mutation(38, "AD-N039");
    }

    function test_AD008_mutation_deploymentId() public {
        _mutation(40, "AD-N041");
    }

    function test_AD008_mutation_target() public {
        _mutation(41, "AD-N042");
    }

    function _mutation(uint256 index, string memory id) internal {
        uint256 state = vm.snapshotState();
        bytes32 base = _run(".cases[7]", "AD-008");
        assertTrue(vm.revertToState(state), "revert");

        string memory at = string.concat(".negativeCases[", vm.toString(index), "]");
        bytes32 mutated = _run(at, id);
        assertTrue(mutated != base, "mutated digest equals the base one");
        assertEq(mutated, _expected(at), "mutated digest");
    }

    /// Publishes the case at `at` on a contract built from it and returns the stored digest.
    function _run(string memory at, string memory id) internal returns (bytes32) {
        assertEq(_id(at), keccak256(bytes(id)), "vector id");
        address target = vm.parseJsonAddress(json, string.concat(at, ".target"));
        bytes32 deploymentId = vm.parseJsonBytes32(json, string.concat(at, ".deploymentId"));

        vm.etch(
            target,
            abi.encodePacked(type(ResultAnchor).creationCode, abi.encode(deploymentId, uint48(1 days), GOVERNANCE))
        );
        (bool ok, bytes memory runtime) = target.call("");
        require(ok, "constructor failed");
        vm.etch(target, runtime);

        ResultAnchor anchor = ResultAnchor(target);
        bytes32 role = anchor.ANCHOR_PUBLISHER_ROLE();
        vm.prank(GOVERNANCE);
        anchor.grantRole(role, OPERATOR);

        bytes32 anchorId = vm.parseJsonBytes32(json, string.concat(at, ".arguments[0].value"));
        bytes32 commitment = vm.parseJsonBytes32(json, string.concat(at, ".arguments[1].value"));
        uint16 schemeVersion = uint16(vm.parseJsonUint(json, string.concat(at, ".arguments[2].value")));
        vm.prank(OPERATOR);
        anchor.publish(anchorId, commitment, schemeVersion, ACTION_ID);
        return anchor.actionDigestOf(ACTION_ID);
    }

    function _id(string memory at) internal view returns (bytes32) {
        return keccak256(bytes(vm.parseJsonString(json, string.concat(at, ".id"))));
    }

    function _expected(string memory at) internal view returns (bytes32) {
        return vm.parseJsonBytes32(json, string.concat(at, ".actionDigest"));
    }
}
