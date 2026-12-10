// SPDX-License-Identifier: UNLICENSED
// PROPOSED, not frozen. DECLARATIONS ONLY, hand-written from CONTRACTS.md sections 3 and 10.
// No function body, not the contract, never deployed. Used only to let solc emit the ABI.
pragma solidity 0.8.34;

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {ERC20Capped} from "@openzeppelin/contracts/token/ERC20/extensions/ERC20Capped.sol";
import {AccessControlDefaultAdminRules} from
    "@openzeppelin/contracts/access/extensions/AccessControlDefaultAdminRules.sol";

abstract contract ComputeToken is ERC20Capped, AccessControlDefaultAdminRules {
    bytes32 public constant FAUCET_MINTER_ROLE = keccak256("FAUCET_MINTER_ROLE");

    event FaucetClaimMinted(
        bytes32 indexed claimId, address indexed recipient, uint256 amount, bytes32 actionDigest
    );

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
    ) ERC20(name_, symbol_) ERC20Capped(cap_) AccessControlDefaultAdminRules(initialAdminDelay, initialGovernance) {}

    function mintClaim(bytes32 claimId, address recipient, uint64 claimEpoch, uint64 expiresAt) external virtual;

    function isClaimMinted(bytes32 claimId) external view virtual returns (bool);

    function actionDigestOf(bytes32 claimId) external view virtual returns (bytes32);

    function mintedInEpoch(uint64 epoch) external view virtual returns (uint256);

    function claimAmount() external view virtual returns (uint256);

    function dailyCap() external view virtual returns (uint256);

    function deploymentId() external view virtual returns (bytes32);
}
