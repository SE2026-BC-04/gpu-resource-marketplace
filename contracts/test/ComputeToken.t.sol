// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {IAccessControl} from "@openzeppelin/contracts/access/IAccessControl.sol";
import {
    IAccessControlDefaultAdminRules
} from "@openzeppelin/contracts/access/extensions/IAccessControlDefaultAdminRules.sol";
import {ERC20Capped} from "@openzeppelin/contracts/token/ERC20/extensions/ERC20Capped.sol";

import {ComputeToken} from "../src/ComputeToken.sol";
import {BaseTest} from "./utils/BaseTest.sol";

abstract contract ComputeTokenFixture is BaseTest {
    // TEST VALUES ONLY. None of these is a release parameter (PENDING_PARAMS stays pending).
    string internal constant TEST_NAME = "Test Credit (test only)";
    string internal constant TEST_SYMBOL = "TFXTC";
    uint8 internal constant TEST_DECIMALS = 18;
    uint256 internal constant TEST_CAP = 1_000e18;
    uint256 internal constant TEST_CLAIM = 100e18;
    uint256 internal constant TEST_DAILY_CAP = 300e18;
    bytes32 internal constant TEST_DEPLOYMENT_ID = keccak256("test deployment");
    uint48 internal constant TEST_ADMIN_DELAY = 1 days;

    address internal constant GOVERNANCE = address(0xA11CE);
    address internal constant MINTER = address(0x1111A);
    address internal constant RECIPIENT = address(0xB0B);
    address internal constant STRANGER = address(0xBAD);

    uint64 internal constant EPOCH = 20_000;
    uint256 internal constant DAY_START = uint256(EPOCH) * 1 days;

    ComputeToken internal token;
    bytes32 internal minterRole;

    function setUp() public virtual {
        vm.warp(DAY_START + 100);
        token = _deploy(TEST_CAP, TEST_CLAIM, TEST_DAILY_CAP, TEST_DEPLOYMENT_ID);
        minterRole = token.FAUCET_MINTER_ROLE();
        vm.prank(GOVERNANCE);
        token.grantRole(minterRole, MINTER);
    }

    function _deploy(uint256 cap_, uint256 claim_, uint256 daily_, bytes32 id_) internal returns (ComputeToken) {
        return new ComputeToken(
            TEST_NAME, TEST_SYMBOL, TEST_DECIMALS, cap_, claim_, daily_, id_, TEST_ADMIN_DELAY, GOVERNANCE
        );
    }

    function _mint(bytes32 claimId) internal {
        uint64 epoch = uint64(block.timestamp / 1 days);
        uint64 expiresAt = uint64(block.timestamp + 1);
        vm.prank(MINTER);
        token.mintClaim(claimId, RECIPIENT, epoch, expiresAt);
    }

    /// SIGNING.md section 8, written out independently of the contract.
    function _digest(address recipient, uint64 epoch, uint64 expiresAt) internal view returns (bytes32) {
        return keccak256(
            abi.encode(
                keccak256("FOXISM:ACTION:V1"),
                token.deploymentId(),
                address(token),
                bytes4(keccak256("mintClaim(bytes32,address,uint64,uint64)")),
                recipient,
                epoch,
                expiresAt
            )
        );
    }

    function _unauthorized(address account, bytes32 role) internal pure returns (bytes memory) {
        return abi.encodeWithSelector(IAccessControl.AccessControlUnauthorizedAccount.selector, account, role);
    }
}

contract ComputeTokenTest is ComputeTokenFixture {
    function test_constructor_configuration() public view {
        assertTrue(keccak256(bytes(token.name())) == keccak256(bytes(TEST_NAME)), "name");
        assertTrue(keccak256(bytes(token.symbol())) == keccak256(bytes(TEST_SYMBOL)), "symbol");
        assertEq(uint256(token.decimals()), 18, "decimals");
        assertEq(token.cap(), TEST_CAP, "cap");
        assertEq(token.claimAmount(), TEST_CLAIM, "claim amount");
        assertEq(token.dailyCap(), TEST_DAILY_CAP, "daily cap");
        assertEq(token.deploymentId(), TEST_DEPLOYMENT_ID, "deploymentId");
        assertEq(token.totalSupply(), 0, "initial supply");
        assertEq(token.defaultAdmin(), GOVERNANCE, "governance");
        assertEq(uint256(token.defaultAdminDelay()), TEST_ADMIN_DELAY, "delay");
        assertEq(minterRole, keccak256("FAUCET_MINTER_ROLE"), "role id");
        assertEq(token.getRoleAdmin(minterRole), bytes32(0), "role admin");
    }

    function test_constructor_refuses_zero_values() public {
        vm.expectRevert(ComputeToken.ZeroValue.selector);
        _deploy(TEST_CAP, TEST_CLAIM, TEST_DAILY_CAP, bytes32(0));
        vm.expectRevert(ComputeToken.ZeroValue.selector);
        _deploy(TEST_CAP, 0, TEST_DAILY_CAP, TEST_DEPLOYMENT_ID);
        vm.expectRevert(ComputeToken.ZeroValue.selector);
        _deploy(TEST_CAP, TEST_CLAIM, 0, TEST_DEPLOYMENT_ID);
        vm.expectRevert(abi.encodeWithSelector(ERC20Capped.ERC20InvalidCap.selector, 0));
        _deploy(0, TEST_CLAIM, TEST_DAILY_CAP, TEST_DEPLOYMENT_ID);
    }

    function test_constructor_refuses_zero_governance() public {
        vm.expectRevert(
            abi.encodeWithSelector(
                IAccessControlDefaultAdminRules.AccessControlInvalidDefaultAdmin.selector, address(0)
            )
        );
        new ComputeToken(
            TEST_NAME,
            TEST_SYMBOL,
            TEST_DECIMALS,
            TEST_CAP,
            TEST_CLAIM,
            TEST_DAILY_CAP,
            TEST_DEPLOYMENT_ID,
            TEST_ADMIN_DELAY,
            address(0)
        );
    }

    function test_mintClaim_mints_fixed_amount_and_binds_digest() public {
        bytes32 claimId = keccak256("claim-1");
        uint64 expiresAt = uint64(block.timestamp + 60);
        bytes32 expected = _digest(RECIPIENT, EPOCH, expiresAt);
        assertTrue(!token.isClaimMinted(claimId), "unused before");
        assertEq(token.actionDigestOf(claimId), bytes32(0), "no digest before");

        vm.expectEmit(address(token));
        emit ComputeToken.FaucetClaimMinted(claimId, RECIPIENT, TEST_CLAIM, expected);
        vm.prank(MINTER);
        token.mintClaim(claimId, RECIPIENT, EPOCH, expiresAt);

        assertEq(token.balanceOf(RECIPIENT), TEST_CLAIM, "balance");
        assertEq(token.totalSupply(), TEST_CLAIM, "supply");
        assertEq(token.mintedInEpoch(EPOCH), TEST_CLAIM, "epoch total");
        assertEq(token.actionDigestOf(claimId), expected, "digest");
        assertTrue(token.isClaimMinted(claimId), "used");
    }

    function test_mintClaim_reuse_reverts_with_same_or_different_arguments() public {
        bytes32 claimId = keccak256("claim-1");
        _mint(claimId);
        bytes32 digest = token.actionDigestOf(claimId);

        vm.expectRevert(ComputeToken.ClaimAlreadyMinted.selector);
        vm.prank(MINTER);
        token.mintClaim(claimId, RECIPIENT, EPOCH, uint64(block.timestamp + 1));

        // The used ID is reported before any other argument is looked at.
        vm.expectRevert(ComputeToken.ClaimAlreadyMinted.selector);
        vm.prank(MINTER);
        token.mintClaim(claimId, address(0), 0, 0);

        assertEq(token.actionDigestOf(claimId), digest, "digest unchanged");
        assertEq(token.totalSupply(), TEST_CLAIM, "one effect");
    }

    function test_mintClaim_requires_minter_role_for_every_other_account() public {
        address[3] memory others = [GOVERNANCE, STRANGER, address(this)];
        for (uint256 i = 0; i < others.length; i++) {
            vm.expectRevert(_unauthorized(others[i], minterRole));
            vm.prank(others[i]);
            token.mintClaim(keccak256("claim-1"), RECIPIENT, EPOCH, uint64(block.timestamp + 1));
        }
        assertTrue(!token.isClaimMinted(keccak256("claim-1")), "not consumed");
        assertEq(token.totalSupply(), 0, "no effect");
    }

    function test_mintClaim_refuses_zero_claim_id_and_recipient() public {
        vm.expectRevert(ComputeToken.ZeroValue.selector);
        vm.prank(MINTER);
        token.mintClaim(bytes32(0), RECIPIENT, EPOCH, uint64(block.timestamp + 1));

        vm.expectRevert(ComputeToken.ZeroValue.selector);
        vm.prank(MINTER);
        token.mintClaim(keccak256("claim-1"), address(0), EPOCH, uint64(block.timestamp + 1));
    }

    function test_mintClaim_requires_current_epoch() public {
        uint64[2] memory wrong = [EPOCH - 1, EPOCH + 1];
        for (uint256 i = 0; i < wrong.length; i++) {
            vm.expectRevert(ComputeToken.WrongClaimEpoch.selector);
            vm.prank(MINTER);
            token.mintClaim(keccak256("claim-1"), RECIPIENT, wrong[i], uint64(block.timestamp + 1));
        }
    }

    function test_mintClaim_expiry_boundaries() public {
        vm.expectRevert(ComputeToken.ClaimExpired.selector);
        vm.prank(MINTER);
        token.mintClaim(keccak256("a"), RECIPIENT, EPOCH, uint64(block.timestamp));

        vm.expectRevert(ComputeToken.ClaimExpiryTooLate.selector);
        vm.prank(MINTER);
        token.mintClaim(keccak256("a"), RECIPIENT, EPOCH, uint64(DAY_START + 1 days + 1));

        // The end of the epoch itself is allowed.
        vm.prank(MINTER);
        token.mintClaim(keccak256("a"), RECIPIENT, EPOCH, uint64(DAY_START + 1 days));
        assertTrue(token.isClaimMinted(keccak256("a")), "minted");
    }

    function test_reverted_claim_consumes_nothing() public {
        bytes32 claimId = keccak256("claim-1");
        vm.expectRevert(ComputeToken.ClaimExpired.selector);
        vm.prank(MINTER);
        token.mintClaim(claimId, RECIPIENT, EPOCH, uint64(block.timestamp));
        assertEq(token.actionDigestOf(claimId), bytes32(0), "not consumed");
        _mint(claimId);
        assertTrue(token.isClaimMinted(claimId), "usable later");
    }

    function test_daily_cap_and_reset_next_epoch() public {
        _mint(keccak256("1"));
        _mint(keccak256("2"));
        _mint(keccak256("3"));
        assertEq(token.mintedInEpoch(EPOCH), TEST_DAILY_CAP, "at cap");

        vm.expectRevert(ComputeToken.DailyCapExceeded.selector);
        vm.prank(MINTER);
        token.mintClaim(keccak256("4"), RECIPIENT, EPOCH, uint64(block.timestamp + 1));

        vm.warp(DAY_START + 1 days);
        _mint(keccak256("4"));
        assertEq(token.mintedInEpoch(EPOCH + 1), TEST_CLAIM, "new epoch");
        assertEq(token.totalSupply(), 4 * TEST_CLAIM, "supply");
    }

    function test_supply_cap_uses_library_error() public {
        token = _deploy(250e18, TEST_CLAIM, TEST_DAILY_CAP, TEST_DEPLOYMENT_ID);
        vm.prank(GOVERNANCE);
        token.grantRole(minterRole, MINTER);
        _mint(keccak256("1"));
        _mint(keccak256("2"));
        vm.expectRevert(abi.encodeWithSelector(ERC20Capped.ERC20ExceededCap.selector, 300e18, 250e18));
        vm.prank(MINTER);
        token.mintClaim(keccak256("3"), RECIPIENT, EPOCH, uint64(block.timestamp + 1));
        assertEq(token.actionDigestOf(keccak256("3")), bytes32(0), "not consumed");
        assertEq(token.mintedInEpoch(EPOCH), 200e18, "epoch total unchanged");
    }

    function test_revoke_is_immediate() public {
        vm.prank(GOVERNANCE);
        token.revokeRole(minterRole, MINTER);
        vm.expectRevert(_unauthorized(MINTER, minterRole));
        vm.prank(MINTER);
        token.mintClaim(keccak256("claim-1"), RECIPIENT, EPOCH, uint64(block.timestamp + 1));
    }

    function test_only_governance_grants_roles() public {
        vm.expectRevert(_unauthorized(MINTER, bytes32(0)));
        vm.prank(MINTER);
        token.grantRole(minterRole, STRANGER);
        vm.expectRevert(_unauthorized(address(this), bytes32(0)));
        token.grantRole(minterRole, STRANGER);
    }

    function test_default_admin_cannot_be_granted_or_revoked_directly() public {
        vm.expectRevert(IAccessControlDefaultAdminRules.AccessControlEnforcedDefaultAdminRules.selector);
        vm.prank(GOVERNANCE);
        token.grantRole(bytes32(0), STRANGER);
        vm.expectRevert(IAccessControlDefaultAdminRules.AccessControlEnforcedDefaultAdminRules.selector);
        vm.prank(GOVERNANCE);
        token.revokeRole(bytes32(0), GOVERNANCE);
    }

    function test_admin_handover_is_two_step_and_delayed() public {
        vm.prank(GOVERNANCE);
        token.beginDefaultAdminTransfer(STRANGER);
        (, uint48 schedule) = token.pendingDefaultAdmin();
        vm.expectRevert(
            abi.encodeWithSelector(
                IAccessControlDefaultAdminRules.AccessControlEnforcedDefaultAdminDelay.selector, schedule
            )
        );
        vm.prank(STRANGER);
        token.acceptDefaultAdminTransfer();

        vm.warp(uint256(schedule) + 1);
        vm.prank(STRANGER);
        token.acceptDefaultAdminTransfer();
        assertEq(token.defaultAdmin(), STRANGER, "new governance");
    }

    function test_deploymentId_survives_use_and_admin_change() public {
        _mint(keccak256("1"));
        vm.prank(GOVERNANCE);
        token.beginDefaultAdminTransfer(STRANGER);
        vm.warp(block.timestamp + TEST_ADMIN_DELAY + 1);
        vm.prank(STRANGER);
        token.acceptDefaultAdminTransfer();
        assertEq(token.deploymentId(), TEST_DEPLOYMENT_ID, "immutable");
    }

    function test_unknown_records_do_not_revert() public view {
        assertEq(token.actionDigestOf(keccak256("never")), bytes32(0), "digest");
        assertTrue(!token.isClaimMinted(keccak256("never")), "claim");
        assertEq(token.mintedInEpoch(1), 0, "epoch");
    }

    function test_transfer_approve_transferFrom() public {
        _mint(keccak256("1"));
        vm.prank(RECIPIENT);
        token.approve(STRANGER, 10);
        vm.prank(STRANGER);
        token.transferFrom(RECIPIENT, STRANGER, 10);
        assertEq(token.balanceOf(STRANGER), 10, "moved");
        assertEq(token.totalSupply(), TEST_CLAIM, "no fee, no burn");
    }

    function testFuzz_mintClaim_digest_binds_arguments(bytes32 claimId, address recipient, uint32 lifetime) public {
        if (claimId == bytes32(0) || recipient == address(0)) return;
        uint64 expiresAt = uint64(bound(lifetime, block.timestamp + 1, DAY_START + 1 days));
        vm.prank(MINTER);
        token.mintClaim(claimId, recipient, EPOCH, expiresAt);
        assertEq(token.actionDigestOf(claimId), _digest(recipient, EPOCH, expiresAt), "digest");
        assertEq(token.balanceOf(recipient), TEST_CLAIM, "amount");

        vm.expectRevert(ComputeToken.ClaimAlreadyMinted.selector);
        vm.prank(MINTER);
        token.mintClaim(claimId, recipient, EPOCH, expiresAt);
    }

    function testFuzz_mintClaim_time_window(uint64 claimEpoch, uint64 expiresAt) public {
        bool valid = claimEpoch == EPOCH && expiresAt > block.timestamp && expiresAt <= DAY_START + 1 days;
        vm.prank(MINTER);
        try token.mintClaim(keccak256("c"), RECIPIENT, claimEpoch, expiresAt) {
            assertTrue(valid, "accepted outside the window");
        } catch {
            assertTrue(!valid, "refused inside the window");
        }
    }

    function testFuzz_unauthorized_caller_has_no_effect(address caller, bytes32 claimId) public {
        if (caller == MINTER) return;
        vm.expectRevert(_unauthorized(caller, minterRole));
        vm.prank(caller);
        token.mintClaim(claimId, RECIPIENT, EPOCH, uint64(block.timestamp + 1));
        assertEq(token.totalSupply(), 0, "no effect");
    }
}
