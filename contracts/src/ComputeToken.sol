// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {ERC20Capped} from "@openzeppelin/contracts/token/ERC20/extensions/ERC20Capped.sol";
import {
    AccessControlDefaultAdminRules
} from "@openzeppelin/contracts/access/extensions/AccessControlDefaultAdminRules.sol";

import {ACTION_DOMAIN} from "./ActionDigest.sol";

/// Capped ERC-20 test credit (C-ABI CONTRACTS.md sections 3 and 10). It has no financial value.
/// The only mint is `mintClaim`; there is no burn, fee, permit or cap setter.
contract ComputeToken is ERC20Capped, AccessControlDefaultAdminRules {
    bytes32 public constant FAUCET_MINTER_ROLE = keccak256("FAUCET_MINTER_ROLE");

    uint8 private immutable _tokenDecimals;
    uint256 public immutable claimAmount;
    uint256 public immutable dailyCap;
    bytes32 public immutable deploymentId;

    /// The claim ID is the action ID of `mintClaim`. An entry is written once and never changed.
    mapping(bytes32 claimId => bytes32 digest) private _actionDigests;
    mapping(uint64 epoch => uint256 amount) private _mintedInEpoch;

    event FaucetClaimMinted(bytes32 indexed claimId, address indexed recipient, uint256 amount, bytes32 actionDigest);

    error ZeroValue();
    error ClaimAlreadyMinted();
    error WrongClaimEpoch();
    error ClaimExpired();
    error ClaimExpiryTooLate();
    error DailyCapExceeded();

    constructor(
        string memory name_,
        string memory symbol_,
        uint8 decimals_,
        uint256 cap_,
        uint256 claimAmount_,
        uint256 dailyCap_,
        bytes32 deploymentId_,
        uint48 initialAdminDelay,
        address initialGovernance
    ) ERC20(name_, symbol_) ERC20Capped(cap_) AccessControlDefaultAdminRules(initialAdminDelay, initialGovernance) {
        if (claimAmount_ == 0 || dailyCap_ == 0 || deploymentId_ == bytes32(0)) revert ZeroValue();
        _tokenDecimals = decimals_;
        claimAmount = claimAmount_;
        dailyCap = dailyCap_;
        deploymentId = deploymentId_;
    }

    /// Mints the fixed claim amount once per claim ID, inside the current UTC day of chain time.
    function mintClaim(bytes32 claimId, address recipient, uint64 claimEpoch, uint64 expiresAt)
        external
        onlyRole(FAUCET_MINTER_ROLE)
    {
        if (claimId == bytes32(0)) revert ZeroValue();
        if (_actionDigests[claimId] != bytes32(0)) revert ClaimAlreadyMinted();
        if (recipient == address(0)) revert ZeroValue();
        if (claimEpoch != block.timestamp / 1 days) revert WrongClaimEpoch();
        if (block.timestamp >= expiresAt) revert ClaimExpired();
        if (expiresAt > (uint256(claimEpoch) + 1) * 1 days) revert ClaimExpiryTooLate();
        uint256 minted = _mintedInEpoch[claimEpoch] + claimAmount;
        if (minted > dailyCap) revert DailyCapExceeded();

        bytes32 digest = _mintClaimDigest(recipient, claimEpoch, expiresAt);
        _actionDigests[claimId] = digest;
        _mintedInEpoch[claimEpoch] = minted;
        _mint(recipient, claimAmount); // reverts above the supply cap
        emit FaucetClaimMinted(claimId, recipient, claimAmount, digest);
    }

    /// Not proof that an intended claim ran: compare `actionDigestOf` (CONTRACTS.md section 10.3).
    function isClaimMinted(bytes32 claimId) external view returns (bool) {
        return _actionDigests[claimId] != bytes32(0);
    }

    function actionDigestOf(bytes32 claimId) external view returns (bytes32) {
        return _actionDigests[claimId];
    }

    function mintedInEpoch(uint64 epoch) external view returns (uint256) {
        return _mintedInEpoch[epoch];
    }

    function decimals() public view override returns (uint8) {
        return _tokenDecimals;
    }

    function _mintClaimDigest(address recipient, uint64 claimEpoch, uint64 expiresAt) internal view returns (bytes32) {
        return keccak256(
            abi.encode(
                ACTION_DOMAIN, deploymentId, address(this), this.mintClaim.selector, recipient, claimEpoch, expiresAt
            )
        );
    }
}
