// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

// Domain of the action digest (C-ABI SIGNING.md section 8):
// keccak256(abi.encode(ACTION_DOMAIN, deploymentId, address(this), selector, ...arguments)).
bytes32 constant ACTION_DOMAIN = keccak256("FOXISM:ACTION:V1");
