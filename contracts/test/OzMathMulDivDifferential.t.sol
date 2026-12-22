// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {BaseTest} from "./utils/BaseTest.sol";

/// External wrapper: Math is an internal library, so reverts are observable only across a call boundary.
contract OzMathHarness {
    function mulDiv(uint256 x, uint256 y, uint256 d) external pure returns (uint256) {
        return Math.mulDiv(x, y, d);
    }

    function invMod(uint256 a, uint256 n) external pure returns (uint256) {
        return Math.invMod(a, n);
    }
}

/// C-ACC (C05B/C05C) evidence for the 10 vendor Slither findings in OpenZeppelin 5.6.1 Math.sol
/// (incorrect-exp and 8x divide-before-multiply in mulDiv, 1x divide-before-multiply in invMod).
/// This is an algorithmic differential, NOT a waiver: the findings stay in the report and no disposition is
/// recorded by this file. The references below are written independently of Math.sol:
///   - 512-bit product by 128-bit limb schoolbook multiplication (not Math.mul512),
///   - 512 by 256 bit division by bitwise restoring long division (not the modular-inverse method),
///   - gcd by the textbook Euclid loop (not the extended Euclid used by Math.invMod).
contract OzMathMulDivDifferentialTest is BaseTest {
    uint256 internal constant MAX = type(uint256).max;
    bytes internal constant PANIC_OVERFLOW = abi.encodeWithSignature("Panic(uint256)", uint256(0x11));
    bytes internal constant PANIC_DIV_ZERO = abi.encodeWithSignature("Panic(uint256)", uint256(0x12));

    OzMathHarness internal h;

    function setUp() public {
        h = new OzMathHarness();
    }

    // ------------------------------------------------------------------ independent references

    /// x * y as (hi, lo) with 2^256 * hi + lo, by schoolbook multiplication on 128-bit limbs.
    function _mul512(uint256 x, uint256 y) internal pure returns (uint256 hi, uint256 lo) {
        unchecked {
            uint256 m = type(uint128).max;
            uint256 x0 = x & m;
            uint256 x1 = x >> 128;
            uint256 y0 = y & m;
            uint256 y1 = y >> 128;
            uint256 p00 = x0 * y0;
            uint256 p01 = x0 * y1;
            uint256 p10 = x1 * y0;
            uint256 p11 = x1 * y1;
            uint256 mid = p01 + p10;
            uint256 midCarry = mid < p01 ? 1 : 0;
            lo = p00 + (mid << 128);
            uint256 loCarry = lo < p00 ? 1 : 0;
            hi = p11 + (mid >> 128) + (midCarry << 128) + loCarry;
        }
    }

    /// floor((hi * 2^256 + lo) / d) as (qhi, qlo) and the remainder, by bitwise restoring long division. d != 0.
    function _div512(uint256 hi, uint256 lo, uint256 d) internal pure returns (uint256 qhi, uint256 qlo, uint256 rem) {
        unchecked {
            uint256 r = 0;
            for (uint256 i = 512; i > 0; --i) {
                uint256 bitIndex = i - 1;
                uint256 bit = bitIndex >= 256 ? (hi >> (bitIndex - 256)) & 1 : (lo >> bitIndex) & 1;
                uint256 carry = r >> 255;
                r = (r << 1) | bit;
                if (carry == 1 || r >= d) {
                    r -= d; // wraps correctly when carry == 1 because the true value fits in 256 bits
                    if (bitIndex >= 256) {
                        qhi |= uint256(1) << (bitIndex - 256);
                    } else {
                        qlo |= uint256(1) << bitIndex;
                    }
                }
            }
            rem = r;
        }
    }

    function _gcd(uint256 a, uint256 b) internal pure returns (uint256) {
        while (b != 0) {
            (a, b) = (b, a % b);
        }
        return a;
    }

    /// Cross-checks the reference against itself and the oracle, then asserts mulDiv agrees with it.
    function _checkMulDiv(uint256 x, uint256 y, uint256 d) internal {
        (uint256 hi, uint256 lo) = _mul512(x, y);
        if (d == 0) {
            vm.expectRevert(PANIC_DIV_ZERO);
            h.mulDiv(x, y, d);
            return;
        }
        (uint256 qhi, uint256 qlo, uint256 rem) = _div512(hi, lo, d);
        // the reference division is exact: q * d + rem == x * y, and rem agrees with the EVM mulmod
        assertEq(rem, mulmod(x, y, d), "reference remainder != mulmod");
        assertTrue(rem < d, "reference remainder out of range");
        if (qhi != 0) {
            vm.expectRevert(PANIC_OVERFLOW);
            h.mulDiv(x, y, d);
            return;
        }
        (uint256 phi, uint256 plo) = _mul512(qlo, d);
        unchecked {
            uint256 sum = plo + rem;
            if (sum < plo) phi += 1;
            assertEq(phi, hi, "q*d+rem high != x*y high");
            assertEq(sum, lo, "q*d+rem low != x*y low");
        }
        assertEq(h.mulDiv(x, y, d), qlo, "mulDiv != reference quotient");
    }

    // ------------------------------------------------------------------ mulDiv fuzz differential

    /// Full-width operands: the 512 by 256 branch (high != 0) is the common case.
    function testFuzz_mulDiv_fullWidth_matchesReference(uint256 x, uint256 y, uint256 d) public {
        _checkMulDiv(x, y, d);
    }

    /// Denominator shaped as (odd << k): exercises the power-of-two extraction (`twos`) at every shift.
    function testFuzz_mulDiv_shiftedDenominator_matchesReference(uint256 x, uint256 y, uint256 odd, uint8 k) public {
        uint256 d = (odd | 1) << (k % 256);
        _checkMulDiv(x, y, d);
    }

    /// Operands below 2^128 so that high == 0 and the plain 256 by 256 branch is taken.
    function testFuzz_mulDiv_smallOperands_matchesReference(uint128 x, uint128 y, uint256 d) public {
        _checkMulDiv(x, y, d);
    }

    /// Denominator forced above `high`, so the quotient always fits and the success path is always compared.
    function testFuzz_mulDiv_resultFits_matchesReference(uint256 x, uint256 y, uint256 dRaw) public {
        (uint256 hi,) = _mul512(x, y);
        uint256 d = hi + 1 + (dRaw % (MAX - hi)); // hi <= 2^256 - 2, so MAX - hi >= 1; d in [hi + 1, MAX]
        (uint256 qhi,,) = _div512(hi, _lo(x, y), d);
        assertEq(qhi, 0, "d > high must imply a 256-bit quotient");
        _checkMulDiv(x, y, d);
    }

    function _lo(uint256 x, uint256 y) internal pure returns (uint256 lo) {
        unchecked {
            lo = x * y;
        }
    }

    /// Cross-check of the two independent reference pieces against the EVM's own `mulmod`/wrapping product.
    function testFuzz_reference_product_isConsistent(uint256 x, uint256 y) public pure {
        (uint256 hi, uint256 lo) = _mul512(x, y);
        assertEq(lo, _lo(x, y), "reference low != wrapping product");
        // x * y mod (2^256 - 1) == (hi + lo) mod (2^256 - 1)
        uint256 folded;
        unchecked {
            folded = hi + lo;
            if (folded < hi) folded += 1;
        }
        assertEq(folded % MAX, mulmod(x, y, MAX), "reference high != mulmod fold");
    }

    // ------------------------------------------------------------------ mulDiv edge cases

    function test_mulDiv_denominatorZero_reverts_bothBranches() public {
        vm.expectRevert(PANIC_DIV_ZERO);
        h.mulDiv(1, 1, 0); // high == 0 branch
        vm.expectRevert(PANIC_DIV_ZERO);
        h.mulDiv(MAX, MAX, 0); // high != 0 branch
        vm.expectRevert(PANIC_DIV_ZERO);
        h.mulDiv(0, 0, 0);
    }

    function test_mulDiv_overflow_reverts() public {
        vm.expectRevert(PANIC_OVERFLOW);
        h.mulDiv(MAX, MAX, 1);
        vm.expectRevert(PANIC_OVERFLOW);
        h.mulDiv(1 << 255, 2, 1); // exactly 2^256
        vm.expectRevert(PANIC_OVERFLOW);
        h.mulDiv(MAX, MAX, MAX - 1);
        vm.expectRevert(PANIC_OVERFLOW);
        h.mulDiv(1 << 255, 1 << 255, 1 << 254); // denominator == high
        vm.expectRevert(PANIC_OVERFLOW);
        h.mulDiv(1 << 255, 1 << 255, 1 << 253); // denominator < high
    }

    function test_mulDiv_maxValues_exact() public view {
        assertEq(h.mulDiv(MAX, MAX, MAX), MAX, "max*max/max");
        assertEq(h.mulDiv(MAX, 1, 1), MAX, "max*1/1");
        assertEq(h.mulDiv(MAX, 1, MAX), 1, "max*1/max");
        assertEq(h.mulDiv(1 << 255, 2, 2), 1 << 255, "2^255*2/2");
        assertEq(h.mulDiv(MAX, MAX - 1, MAX), MAX - 1, "max*(max-1)/max");
        assertEq(h.mulDiv(0, MAX, 1), 0, "0*max/1");
        assertEq(h.mulDiv(MAX, 0, MAX), 0, "max*0/max");
        assertEq(h.mulDiv(1 << 128, 1 << 128, 1 << 128), 1 << 128, "2^128*2^128/2^128");
        // smallest denominator that still fits for x = y = 2^255 (x*y = 2^510, high = 2^254)
        assertEq(
            h.mulDiv(1 << 255, 1 << 255, (1 << 254) + 1), _refQuotient(1 << 255, 1 << 255, (1 << 254) + 1), "boundary"
        );
    }

    function _refQuotient(uint256 x, uint256 y, uint256 d) internal pure returns (uint256 qlo) {
        (uint256 hi, uint256 lo) = _mul512(x, y);
        uint256 qhi;
        (qhi, qlo,) = _div512(hi, lo, d);
        require(qhi == 0, "reference overflow");
    }

    function test_mulDiv_floorsTowardZero() public view {
        assertEq(h.mulDiv(10, 10, 3), 33, "100/3");
        assertEq(h.mulDiv(MAX, MAX, MAX), MAX, "max^2/max");
        assertEq(h.mulDiv(7, 1, 2), 3, "7/2");
    }

    // ------------------------------------------------------------------ finding: incorrect-exp (Math.sol:259)

    /// `(3 * d) ^ 2` is deliberately XOR: the classic 4-bit-correct seed for the inverse of an odd d mod 2^256.
    /// Exhaustive over all 8 odd residues mod 16: seed * d == 1 (mod 16).
    function test_incorrectExp_seedIsXor_exhaustiveOddResidues() public pure {
        for (uint256 d = 1; d < 16; d += 2) {
            uint256 seed = (3 * d) ^ 2;
            assertEq((seed * d) % 16, 1, "XOR seed not a 4-bit inverse");
        }
    }

    /// Reading `^` as exponentiation would not give an inverse: shows the finding's literal reading is not the
    /// intended arithmetic (for d = 1: (3*1)**2 = 9, 9 * 1 mod 16 != 1).
    function test_incorrectExp_exponentReadingWouldBeWrong() public pure {
        uint256 wrong;
        for (uint256 d = 1; d < 16; d += 2) {
            uint256 expSeed = (3 * d) ** 2;
            if ((expSeed * d) % 16 != 1) wrong += 1;
        }
        assertTrue(wrong > 0, "exponent reading unexpectedly valid for every odd residue");
    }

    /// For any odd d the seed holds mod 2^4 and each Newton-Raphson step doubles the exact bits: the lines
    /// 263-268 (6 steps) reach 2^256, which is what makes the division by multiplication exact.
    function testFuzz_newtonInverse_doublesCorrectBits(uint256 dRaw) public pure {
        uint256 d = dRaw | 1;
        uint256 inv;
        unchecked {
            inv = (3 * d) ^ 2;
            assertEq((d * inv) % 16, 1, "seed mod 2^4");
            uint256 bits = 4;
            for (uint256 step = 0; step < 6; ++step) {
                inv *= 2 - d * inv;
                bits *= 2;
                if (bits < 256) {
                    assertEq((d * inv) % (uint256(1) << bits), 1, "step precision");
                } else {
                    assertEq(d * inv, 1, "full 256-bit inverse");
                }
            }
        }
    }

    // ------------------------------------------------------------------ finding: divide-before-multiply (mulDiv)

    /// `denominator / twos` (244) and `low / twos` (247) divide by the exact largest power-of-two divisor, so the
    /// division is exact (no remainder lost) and the later multiplications by `inverse` stay correct modulo 2^256.
    function testFuzz_twosDivision_isExact(uint256 dRaw) public pure {
        uint256 d = dRaw == 0 ? 1 : dRaw;
        uint256 twos;
        unchecked {
            twos = d & (0 - d);
        }
        assertTrue(twos > 0 && (twos & (twos - 1)) == 0, "twos is a power of two");
        assertEq(d % twos, 0, "twos divides d exactly");
        assertTrue((d / twos) & 1 == 1, "d / twos is odd");
    }

    // ------------------------------------------------------------------ invMod (finding: divide-before-multiply)

    function _checkInvMod(uint256 a, uint256 n) internal view {
        uint256 inv = h.invMod(a, n);
        if (n == 0) {
            assertEq(inv, 0, "n == 0 -> 0");
            return;
        }
        if (_gcd(a, n) == 1) {
            assertTrue(inv < n, "inverse out of range");
            assertEq(mulmod(a, inv, n), 1 % n, "a * inv != 1 (mod n)");
        } else {
            assertEq(inv, 0, "non-invertible -> 0");
        }
    }

    function testFuzz_invMod_fullWidth(uint256 a, uint256 n) public view {
        _checkInvMod(a, n);
    }

    /// Small moduli so that gcd != 1 (non-invertible) is hit often.
    function testFuzz_invMod_smallModulus(uint64 a, uint32 n) public view {
        _checkInvMod(a, n);
    }

    /// Prime modulus (secp256k1 group order and field prime): every nonzero residue is invertible.
    function testFuzz_invMod_primeModulus(uint256 a) public view {
        uint256 p1 = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141;
        uint256 p2 = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F;
        _checkInvMod(a, p1);
        _checkInvMod(a, p2);
        if (a % p1 != 0) assertTrue(h.invMod(a, p1) != 0, "prime modulus invertible");
        if (a % p2 != 0) assertTrue(h.invMod(a, p2) != 0, "prime modulus invertible");
    }

    /// Line 339-348: the update `gcd - remainder * quotient` is the Euclid remainder `gcd % remainder`
    /// and `remainder * quotient <= gcd`, so the "multiplication on a division result" cannot overflow or lose bits.
    function testFuzz_invMod_remainderUpdateIsModulo(uint256 g, uint256 r) public pure {
        if (r == 0) r = 1;
        uint256 q = g / r;
        // r * q <= g, so no overflow even though the loop body is unchecked
        assertTrue(q == 0 || r <= g / q, "r*q would overflow");
        assertEq(g - r * q, g % r, "update != g % r");
    }

    function test_invMod_edges() public view {
        assertEq(h.invMod(3, 7), 5, "3^-1 mod 7");
        assertEq(h.invMod(2, 4), 0, "gcd 2");
        assertEq(h.invMod(0, 7), 0, "a = 0");
        assertEq(h.invMod(7, 7), 0, "a = n");
        assertEq(h.invMod(5, 0), 0, "n = 0");
        assertEq(h.invMod(5, 1), 0, "n = 1 -> 0 (1 % 1 == 0)");
        assertEq(h.invMod(MAX, MAX), 0, "a % n == 0");
        assertEq(h.invMod(MAX, MAX - 1), 1, "max mod (max-1) == 1");
        assertEq(h.invMod(1, MAX), 1, "1^-1");
        _checkInvMod(MAX - 1, MAX);
        _checkInvMod(MAX, 1 << 255);
    }
}
