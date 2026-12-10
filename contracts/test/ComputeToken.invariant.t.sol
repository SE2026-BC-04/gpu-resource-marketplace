// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {ComputeToken} from "../src/ComputeToken.sol";
import {ComputeTokenFixture} from "./ComputeToken.t.sol";
import {BaseTest} from "./utils/BaseTest.sol";

/// Drives the token with a small pool of claim IDs, so that reuse happens often.
contract ClaimHandler is BaseTest {
    ComputeToken internal immutable token;
    address internal immutable minter;
    address internal constant RECIPIENT = address(0xB0B);
    uint256 internal constant POOL = 24;

    mapping(bytes32 claimId => bytes32 digest) public firstDigest;
    bytes32[] public used;
    uint64[] public epochs;
    uint256 public mints;

    constructor(ComputeToken token_, address minter_) {
        token = token_;
        minter = minter_;
    }

    function usedCount() external view returns (uint256) {
        return used.length;
    }

    function epochCount() external view returns (uint256) {
        return epochs.length;
    }

    function mint(uint256 idSeed, uint256 lifetime) external {
        bytes32 claimId = keccak256(abi.encode(bound(idSeed, 1, POOL)));
        uint64 epoch = uint64(block.timestamp / 1 days);
        uint64 expiresAt = uint64(bound(lifetime, block.timestamp + 1, (uint256(epoch) + 1) * 1 days));
        bool wasUsed = firstDigest[claimId] != bytes32(0);

        vm.prank(minter);
        try token.mintClaim(claimId, RECIPIENT, epoch, expiresAt) {
            require(!wasUsed, "claim ID used twice");
            firstDigest[claimId] = token.actionDigestOf(claimId);
            require(firstDigest[claimId] != bytes32(0), "no digest stored");
            used.push(claimId);
            epochs.push(epoch);
            mints++;
        } catch (bytes memory reason) {
            if (wasUsed) require(bytes4(reason) == ComputeToken.ClaimAlreadyMinted.selector, "wrong error");
            else require(token.actionDigestOf(claimId) == bytes32(0), "reverted call consumed the ID");
        }
    }

    function mintWithoutRole(address caller, bytes32 claimId) external {
        if (caller == minter) return;
        uint256 supply = token.totalSupply();
        uint64 epoch = uint64(block.timestamp / 1 days);
        vm.prank(caller);
        try token.mintClaim(claimId, RECIPIENT, epoch, uint64(block.timestamp + 1)) {
            revert("unauthorized mint");
        } catch {}
        require(token.totalSupply() == supply, "unauthorized effect");
    }

    function passTime(uint256 secondsAhead) external {
        vm.warp(block.timestamp + bound(secondsAhead, 1, 12 hours));
    }
}

contract ComputeTokenInvariantTest is ComputeTokenFixture {
    ClaimHandler internal handler;

    function setUp() public override {
        super.setUp();
        handler = new ClaimHandler(token, MINTER);
    }

    function targetContracts() public view returns (address[] memory targets) {
        targets = new address[](1);
        targets[0] = address(handler);
    }

    /// INV-01
    function invariant_supply_never_exceeds_cap() public view {
        assertTrue(token.totalSupply() <= token.cap(), "cap exceeded");
    }

    /// INV-01, INV-02: every unit of supply comes from one successful claim.
    function invariant_supply_is_one_fixed_amount_per_claim() public view {
        assertEq(token.totalSupply(), handler.mints() * TEST_CLAIM, "supply");
        assertEq(handler.usedCount(), handler.mints(), "claims");
    }

    /// INV-01
    function invariant_daily_mint_is_bounded() public view {
        for (uint256 i = 0; i < handler.epochCount(); i++) {
            assertTrue(token.mintedInEpoch(handler.epochs(i)) <= TEST_DAILY_CAP, "daily cap exceeded");
        }
    }

    /// INV-15
    function invariant_stored_digest_never_changes() public view {
        for (uint256 i = 0; i < handler.usedCount(); i++) {
            bytes32 claimId = handler.used(i);
            assertEq(token.actionDigestOf(claimId), handler.firstDigest(claimId), "digest changed");
        }
    }

    function invariant_deploymentId_is_constant() public view {
        assertEq(token.deploymentId(), TEST_DEPLOYMENT_ID, "deploymentId");
    }
}
