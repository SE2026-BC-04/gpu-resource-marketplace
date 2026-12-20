# TV3 C05B / C05C OpenZeppelin Math findings review packet (CACC-SLITHER-V1)

Agent-assisted TV3 note, not a human review. Decision input: TV1 DEC-P3-TV3-CACC-MANIFEST-02 section 2 (issue comment
7881129337). Subject: the 10 vendor Slither findings in pinned OpenZeppelin Contracts 5.6.1 `utils/math/Math.sol`.

**Status: PACKET ONLY. No disposition is recorded.** `contracts/tools/static-analysis/dispositions.json` stays empty; all
10 findings stay in the report and stay blocking. A disposition needs an independent reviewer (TV5, optionally a TV2
second reading) and TV1 approval. No change to `contracts/src`, no global vendor exemption, no path filter, no baseline,
no severity downgrade, no tool version change. OpenZeppelin stays in analysis scope.

Evidence in this packet was produced on Windows (forge 1.10.1, solc 0.8.34, Slither 0.11.6) at base `2bb596f8`. The
report was rerun for this packet and is byte-identical to the committed
`contracts/tools/static-analysis/reports/cacc-slither-v1.json` (same 83 findings, same ids).

## 1. Summary

| Question | Answer | Evidence |
|---|---|---|
| Is the pinned dependency the upstream package? | Yes by integrity: the registry tarball for `@openzeppelin/contracts@5.6.1` hashes to the `package-lock.json` integrity, and its `Math.sol` is byte-identical to the installed file | section 3 |
| Is the arithmetic the intended algorithm? | Yes: Remco Bloemen / Uniswap `mulDiv` (XOR seed, exact division, Newton-Raphson modular inverse) and iterative extended Euclid in `invMod`; the source comments state it | section 4 |
| Does the algorithm hold? | 18 forge tests in `contracts/test/OzMathMulDivDifferential.t.sol`, 512 fuzz runs each, against an independent reference: all pass | section 6 |
| Is any finding reachable from first-party code? | **No.** No first-party file references `Math`; no function in any of the 35 compiled sources calls `mulDiv`, `invMod`, `mul512`, `mulShr`, `modExp` or `invModPrime` from outside `Math.sol`, and `Math.mulDiv`/`invMod` have no caller at all in the compiled sources | section 5 |
| Waiver proposed? | No. This is the evidence packet only | status above |

Non-reachability is evidence for the reviewer, not a waiver: the gate still counts the unreachable library functions
because the wrapper applies no reachability filter and none is proposed.

## 2. Finding identities and locations

Detector identity (Slither 0.11.6, from the installed tool):

- `incorrect-exp`: class `slither.detectors.operations.incorrect_exp.IncorrectOperatorExponentiation`, impact High,
  confidence Medium; "Detect use of bitwise `xor ^` instead of exponential `**`".
- `divide-before-multiply`: class `slither.detectors.statements.divide_before_multiply.DivideBeforeMultiply`, impact
  Medium, confidence Medium; "Solidity's integer division truncates. Thus, performing division before multiplication can
  lead to precision loss."

File for every row: `node_modules/@openzeppelin/contracts/utils/math/Math.sol` (verified at the installed
copy after `npm ci --ignore-scripts`). Ids are the full Slither ids in `reports/cacc-slither-v1.json` (the evidence note
`TV3_C05B_STATIC_ANALYSIS_EVIDENCE.md` uses their first 8 characters).

| # | Finding id (full) | Detector, impact/confidence | Function (lines) | Flagged operation (line) | Later operation (line) |
|---|---|---|---|---|---|
| 1 | `cb31e5c02549cc32f4545b03e02378382fdd3b60ba8def41bb31d0a2892de618` | incorrect-exp, High/Medium | `mulDiv` (206-277) | `inverse = (3 * denominator) ^ 2` (259) | n/a |
| 2 | `321d1fef2c65c414ce9e32cb9ca06c928081468c8933fabce1bcc04e4c7b370d` | divide-before-multiply, Medium/Medium | `mulDiv` (206-277) | `low = low / twos` (247) | `result = low * inverse` (274) |
| 3 | `46101a439a6ca4b477925b21e196352ac107c065eb02d78b99627af63f68cecd` | divide-before-multiply, Medium/Medium | `mulDiv` (206-277) | `denominator = denominator / twos` (244) | `inverse *= 2 - denominator * inverse` (268) |
| 4 | `6531447186da49c2c9cc56c9a15cd0be691dd1fb1816f73202712f99b6a61167` | divide-before-multiply, Medium/Medium | `mulDiv` (206-277) | `denominator = denominator / twos` (244) | `inverse = (3 * denominator) ^ 2` (259) |
| 5 | `684a24495ce698fd6c27846d3fda6a1e1ad15b20dce1039f86c14d55326366df` | divide-before-multiply, Medium/Medium | `mulDiv` (206-277) | `denominator = denominator / twos` (244) | `inverse *= 2 - denominator * inverse` (266) |
| 6 | `7a163fd49492e563becb7693a0f13bfb295c6b635f15c5c7084bbda666027c60` | divide-before-multiply, Medium/Medium | `mulDiv` (206-277) | `denominator = denominator / twos` (244) | `inverse *= 2 - denominator * inverse` (267) |
| 7 | `b635b99497ad5edd9e835a8fc9e828a18047ffdcb71b57ffda992cca0ae9fea8` | divide-before-multiply, Medium/Medium | `mulDiv` (206-277) | `denominator = denominator / twos` (244) | `inverse *= 2 - denominator * inverse` (264) |
| 8 | `d92beaa20741db07d76a2539a33a5a8e9e783c16af88df8f03acb484a2ca30b7` | divide-before-multiply, Medium/Medium | `mulDiv` (206-277) | `denominator = denominator / twos` (244) | `inverse *= 2 - denominator * inverse` (263) |
| 9 | `df415df764da49062ba6548e91cfb4dbda97c89506870402a02f7c6ccac9e9c2` | divide-before-multiply, Medium/Medium | `mulDiv` (206-277) | `denominator = denominator / twos` (244) | `inverse *= 2 - denominator * inverse` (265) |
| 10 | `3e21bbc49957da86de9174ff7938f28694f051eb8f5f0769d249e7712176df74` | divide-before-multiply, Medium/Medium | `invMod` (317-363) | `quotient = gcd / remainder` (339) | `(gcd, remainder) = (remainder, gcd - remainder * quotient)` (341-348) |

Counts: 1 High + 9 Medium vendor findings (8 on `mulDiv` rows 2-9, 1 on `invMod` row 10). The 11th unresolved
Medium is the first-party `unused-return` finding `96bc6818` on `JobEscrow.sol:259`; it is a separate decision (TV1
section 1, option A) and not part of this packet.

Grouping by identical rationale (each id stays individually traceable above):

- Group A, row 1: `^` is intentional XOR in the inverse seed.
- Group B, rows 3-9 (7 findings) and row 2: the division is by `twos`, the largest power of two dividing the
  denominator, so it is exact; the following multiplications are modular (mod 2^256) steps of an exact-division
  algorithm, not a precision-losing "round then scale".
- Group C, row 10: the Euclid remainder update `gcd - remainder * quotient` equals `gcd % remainder`.

## 3. Upstream provenance and integrity

| Item | Value |
|---|---|
| Declared dependency | `contracts/package.json`: `"@openzeppelin/contracts": "5.6.1"` (exact) |
| Lock entry | `contracts/package-lock.json`: version `5.6.1`, resolved `https://registry.npmjs.org/@openzeppelin/contracts/-/contracts-5.6.1.tgz` |
| Lock integrity | `sha512-Ly6SlsVJ3mj+b18W3R8gNufB7dTICT105fJhodGAGgyC2oqnBAhqSiNDJ8V8DLY05cCz81GLI0CU5vNYA1EC/w==` |
| Installed by | `npm ci --ignore-scripts` in `contracts/` (npm verifies the tarball against the lock integrity at install) |
| Independent integrity check | `npm pack @openzeppelin/contracts@5.6.1` into a scratch directory; sha512 of the resulting `openzeppelin-contracts-5.6.1.tgz` (346,420 bytes) computed with node `crypto` = `sha512-Ly6SlsVJ3mj+b18W3R8gNufB7dTICT105fJhodGAGgyC2oqnBAhqSiNDJ8V8DLY05cCz81GLI0CU5vNYA1EC/w==`: **MATCH** |
| Installed file | `node_modules/@openzeppelin/contracts/utils/math/Math.sol`, sha256 `bdfdbe133991c0c78042957ff5cd97167926fcaf6d15664f3835a076cb066457` |
| Tarball file | `package/utils/math/Math.sol` extracted from the same tarball: same sha256, `cmp` reports identical |
| Header in the file | `SPDX-License-Identifier: MIT`; `OpenZeppelin Contracts (last updated v5.6.0) (utils/math/Math.sol)`; `pragma solidity ^0.8.20` (the file was last changed in 5.6.0 and is carried unchanged in 5.6.1, per its own header; not independently checked) |
| Upstream repository named by the package | `https://github.com/OpenZeppelin/openzeppelin-contracts.git` (package.json `repository`) |

Not done (NOT_RUN): a comparison of this `Math.sol` against the git tag `v5.6.1` in the upstream repository. The package
does not carry a `gitHead`, and no network access to the repository was used, so no claim is made that the npm tarball
equals the tag. What is proven is that the pinned lock integrity, the registry tarball and the installed file agree.
The reviewer may repeat the check against the tag.

The attribution in the `mulDiv` doc comment (lines 199-205) credits Remco Bloemen (https://xn--2-umb.com/21/muldiv),
MIT, with edits by Uniswap Labs.

## 4. Intended arithmetic (source comments, line numbers of the installed file)

`mulDiv(x, y, denominator)` returns `floor(x * y / denominator)` "with full precision. Throws if result overflows a
uint256 or denominator == 0" (lines 200-201).

1. `(high, low) = mul512(x, y)` (208): 512-bit product from `mulmod` and wrapping `mul` (lines 37-45, Chinese
   Remainder reconstruction).
2. `high == 0`: plain `low / denominator`; "Solidity will revert if denominator == 0 ... the surrounding unchecked block does
   not change this fact" (210-216).
3. `denominator <= high` panics, with `DIVISION_BY_ZERO` when `denominator == 0`: "Make sure the result is less than
   2^256. Also prevents denominator == 0" (218-221).
4. "Make division exact by subtracting the remainder from [high low]" using `mulmod(x, y, denominator)` (227-236). After
   this the 512-bit value is an exact multiple of `denominator`.
5. `twos = denominator & (0 - denominator)`: "largest power of two divisor of denominator. Always >= 1" (238-241). Lines
   242-247 divide `denominator` (244) and `low` (247) by `twos` (both exact), and flip `twos` to `2^256 / twos`;
   "If twos is zero, then it becomes one" (249-250). `low |= high * twos` shifts the high bits in (253-254).
6. Seed (259): `inverse = (3 * denominator) ^ 2`. "Invert denominator mod 2^256. Now that denominator is an odd number, it
   has an inverse modulo 2^256 ... Compute the inverse by starting with a seed that is correct for four bits. That is,
   denominator * inv = 1 mod 2^4" (256-259). The `^` is deliberate bitwise XOR.
7. Six Newton-Raphson steps `inverse *= 2 - denominator * inverse` (263-268), annotated "inverse mod 2^8, 2^16, 2^32,
   2^64, 2^128, 2^256": "Thanks to Hensel's lifting lemma, this also works in modular arithmetic, doubling the correct bits
   in each step" (261-262).
8. `result = low * inverse` (274): "Because the division is now exact we can divide by multiplying with the modular
   inverse of denominator. This will give us the correct result modulo 2^256. Since the preconditions guarantee that the
   outcome is less than 2^256, this is the final result" (270-274).

Why each Slither reading is a non-defect (for the reviewer to confirm, with the proofs in section 6):

- Row 1 `incorrect-exp` (259): the operator is XOR on purpose. `(3 * d) ^ 2` is the classic 4-bit inverse of an odd `d`.
  Read as `**` it is not an inverse (for `d = 1`: `(3*1)**2 = 9`, `9 * 1 mod 16 != 1`); tests below cover both readings.
- Rows 2-9: the "division result" is `denominator / twos` (244) or `low / twos` (247), exact by construction (step 5); no
  fractional part is discarded, and the multiplications at 259-268 and 274 are modular arithmetic mod 2^256 where
  multiplying by the inverse *is* the division.

`invMod(a, n)` (lines 307-363): "modular multiplicative inverse of a number in Z/nZ ... If the input value is not
inversible, 0 is returned" (307-312). Iterative extended Euclid ("Used to compute integers x and y such that: ax + ny =
gcd(a, n)", lines 321-333). Row 10: `quotient = gcd / remainder` (339), then `gcd - remainder * quotient` (347-348) is the
Euclid remainder `gcd % remainder`; the source comment states "Can't overflow given that (a % gcd) * (gcd // (a % gcd))
<= gcd where gcd is at most n" (345-346), and `x - y * int256(quotient)` is allowed to wrap by design ("casted to
uint256 so that the next value of y is wrapped around", 354-356). `gcd != 1` returns 0 (360); a negative `x` is mapped to
`n - |x|` (361).

## 5. First-party reachable call paths

### 5.1 Direct use in first-party code

`grep -n "Math" contracts/src/*.sol contracts/test/*.sol` (before the new test) prints nothing. The five first-party files
(`ActionDigest.sol`, `ComputeToken.sol`, `GPURegistry.sol`, `JobEscrow.sol`, `ResultAnchor.sol`) have no `Math.` call, no
`mulDiv`, `mulDivUp`, `invMod`, `mulShr`, `modExp`, `sqrt` or `log*` call. Their OpenZeppelin imports are:

- `ComputeToken.sol:4-6`: `ERC20`, `ERC20Capped`, `AccessControlDefaultAdminRules`
- `GPURegistry.sol:4`, `ResultAnchor.sol:4`: `AccessControlDefaultAdminRules`
- `JobEscrow.sol:4-11`: `IERC20`, `SafeERC20`, `AccessControlDefaultAdminRules`, `ECDSA`, `EIP712`, `ReentrancyGuard`

### 5.2 Indirect use through OpenZeppelin (compiler AST, not grep)

Method: `forge build --ast` into a scratch output directory; for all 35 compiled sources, every `FunctionDefinition` and
`ModifierDefinition` was collected, a call graph was built from `referencedDeclaration` links, and the reverse closure of
each `Math` function of interest was computed (script kept in the TV3 scratch area, not part of the repository).

Import closure of the five first-party files: 35 files. Only three of them import `Math`:
`access/extensions/AccessControlDefaultAdminRules.sol`, `utils/Strings.sol`, `utils/Bytes.sol` (and `Math.sol`
itself imports `Panic.sol`, `SafeCast.sol`).

Math functions that any function outside `Math.sol` calls, in the whole compiled set:

| `Math` function | Called from | Source line |
|---|---|---|
| `min` | `AccessControlDefaultAdminRules._delayChangeWait` | `AccessControlDefaultAdminRules.sol:307` |
| `min` | `Bytes.lastIndexOf`, `Bytes.slice`, `Bytes.splice`, `Bytes.replace`, `Bytes.clz` | `Bytes.sol:61,88-89,119-120,162-164,314` |
| `saturatingAdd` | `Bytes.lastIndexOf` | `Bytes.sol:61` |
| `clz` | `Bytes.clz` | `Bytes.sol:314` |
| `log10` | `Strings.toString` | `Strings.sol:44` |
| `log256` | `Strings.toHexString` | `Strings.sol:74` |

Result for the flagged functions: **no function outside `Math.sol` calls `mulDiv`, `invMod`, `mul512`, `mulShr`,
`modExp` or `invModPrime`.** Inside `Math.sol` the only caller of `mulDiv(x, y, d)` is its rounding overload
`mulDiv(x, y, d, rounding)` (line 283), and that overload has no caller in the compiled set; `invMod` has no caller at all
(`invModPrime`, its only possible user, is itself uncalled). The `mulDiv` and `invMod` users that exist in the
OpenZeppelin package (`GovernorVotesQuorumFraction.sol:63`, `GovernorVotesSuperQuorumFraction.sol:69`, `P256.sol:146,177,216`
and the other files matching the package-wide grep such as `ERC4626.sol`, `Checkpoints.sol`) are not in the first-party
import closure and are not compiled into this project.

The requested OpenZeppelin contracts, one by one:

| OpenZeppelin contract | In the closure | Calls a flagged function? |
|---|---|---|
| `ECDSA`, `EIP712`, `MessageHashUtils`, `ShortStrings` | yes | No. `MessageHashUtils` imports `Strings` (`toEthSignedMessageHash(bytes)` uses `Strings.toString`, line 52) but that path reaches only `Math.log10`, and no first-party code calls it |
| `AccessControl`, `AccessControlDefaultAdminRules` | yes | No; only `Math.min` (line 307) and `SafeCast` |
| `SafeCast` | yes | `SafeCast` is imported by `Math`, not the reverse; it calls nothing flagged |
| `Strings` | yes (via `MessageHashUtils`) | Only `Math.log10` / `Math.log256`, not flagged |
| `Bytes` | yes | Only `Math.min`, `saturatingAdd`, `clz`, not flagged |
| `ERC20`, `ERC20Capped`, `SafeERC20`, `ReentrancyGuard` | yes | No `Math` use |

### 5.3 Verdict per finding

| Finding rows | Reachable from first-party code? | Basis |
|---|---|---|
| 1-9 (`mulDiv`: incorrect-exp and 8 divide-before-multiply) | **Not reachable** | no first-party reference; no caller of `mulDiv` outside `Math.sol` in the compiled set; the rounding overload is uncalled |
| 10 (`invMod`: divide-before-multiply) | **Not reachable** | no caller anywhere in the compiled set |

The detector reports them because Slither analyses every contract in the compiled project, including internal library
functions that no deployed contract calls. Caveats the reviewer should weigh: (a) an unreferenced internal library
function is not emitted into a first-party contract's bytecode by solc; this packet did not diff the deployed bytecode
for it, so that part is by Solidity semantics rather than by byte comparison; (b) reachability could change if a
first-party file or an OpenZeppelin upgrade starts using these functions, so any dependency bump or new `Math` use needs
this check repeated.

## 6. Regression and algorithmic proof

New file `contracts/test/OzMathMulDivDifferential.t.sol` (evidence, not a waiver). It uses references written in the test
that do not reuse `Math.sol` logic: 512-bit product by 128-bit limb schoolbook multiplication (not `Math.mul512`), 512 by
256 bit division by bitwise restoring long division (not the modular-inverse method), and gcd by textbook Euclid (not the
extended Euclid of `Math.invMod`). Fuzz runs: the pinned `foundry.toml` value, 512, no override.

| Test | Covers |
|---|---|
| `testFuzz_mulDiv_fullWidth_matchesReference` | random 256-bit x, y, d: success value equals the reference quotient; remainder equals `mulmod`; `q*d + r == x*y` by independent product; otherwise the exact `Panic(0x11)` / `Panic(0x12)` |
| `testFuzz_mulDiv_shiftedDenominator_matchesReference` | `d = odd << k` for every k: exercises the `twos` extraction (rows 2-9) |
| `testFuzz_mulDiv_smallOperands_matchesReference` | x, y below 2^128: the `high == 0` branch |
| `testFuzz_mulDiv_resultFits_matchesReference` | `d` forced above `high`: the success path is always compared |
| `testFuzz_reference_product_isConsistent` | the schoolbook product against wrapping `*` and `mulmod(x, y, 2^256-1)`, so the reference itself is checked |
| `test_mulDiv_denominatorZero_reverts_bothBranches` | denominator 0 with `high == 0` and `high != 0` and `0*0/0`: `Panic(0x12)` |
| `test_mulDiv_overflow_reverts` | `max*max/1`, exactly 2^256, `max*max/(max-1)`, denominator equal to and below `high`: `Panic(0x11)` |
| `test_mulDiv_maxValues_exact`, `test_mulDiv_floorsTowardZero` | `max*max/max`, `max*1/1`, `max*1/max`, 0 operands, 2^128 cases, the smallest fitting denominator for `2^255 * 2^255`, floor rounding |
| `test_incorrectExp_seedIsXor_exhaustiveOddResidues` | row 1: for all 8 odd residues mod 16, `((3d) ^ 2) * d == 1 mod 16` |
| `test_incorrectExp_exponentReadingWouldBeWrong` | row 1: the `**` reading fails for at least one odd residue (d = 1) |
| `testFuzz_newtonInverse_doublesCorrectBits` | rows 3-9: seed correct mod 2^4, then correct mod 2^8, 2^16, 2^32, 2^64, 2^128 after each step, and `d * inverse == 1 (mod 2^256)` after the sixth |
| `testFuzz_twosDivision_isExact` | rows 2-9: `twos` is a power of two dividing `d`, and `d / twos` is odd |
| `testFuzz_invMod_fullWidth`, `_smallModulus`, `_primeModulus`, `test_invMod_edges` | row 10: `n == 0` gives 0; coprime gives `inv < n` and `mulmod(a, inv, n) == 1 % n`; non-coprime gives 0; secp256k1 order and field prime; `a = 0`, `a = n`, `n = 1`, `a % n == 0`, `max` values |
| `testFuzz_invMod_remainderUpdateIsModulo` | row 10: `g - r * (g / r) == g % r` and `r * q` cannot overflow |

Observed result: `forge test --match-path test/OzMathMulDivDifferential.t.sol`: 18 passed, 0 failed, 0 skipped
(each fuzz test 512 runs). Details in the evidence note section 6.

## 7. What a reviewer must decide (TV1 section 2 conditions)

1. Confirm each of the 10 rows individually against sections 2, 4 and 6. Rows 1, 2-9 and 10 share rationales A, B, C.
2. Confirm the non-reachability evidence of section 5 and decide whether it matters for the gate, since the wrapper does
   not (and this packet does not propose that it should) filter by reachability.
3. Optionally repeat the `v5.6.1` tag comparison of section 3.
4. If approved by TV1, a disposition per finding id would be recorded in `dispositions.json` with `rationale`,
   `approved_by` and `approval_ref`. **None is recorded here.** Any exploitable or unresolved High/Medium finding stays
   blocking.
