import { describe, expect, it } from 'vitest'
// @ts-expect-error plain .mjs build script, no types
import { safetensorsToF16, toHalf } from '../../../scripts/fetch-models.mjs'

/** A safetensors file with the given F32 tensors. */
function safetensors(tensors: Record<string, number[]>): Buffer {
  const header: Record<string, unknown> = {}
  const parts: Buffer[] = []
  let offset = 0
  for (const [name, values] of Object.entries(tensors)) {
    const b = Buffer.alloc(values.length * 4)
    values.forEach((v, i) => b.writeFloatLE(v, i * 4))
    header[name] = {
      dtype: 'F32',
      shape: [values.length],
      data_offsets: [offset, offset + b.length]
    }
    parts.push(b)
    offset += b.length
  }
  const json = Buffer.from(JSON.stringify(header))
  const len = Buffer.alloc(8)
  len.writeBigUInt64LE(BigInt(json.length))
  return Buffer.concat([len, json, ...parts])
}

function halfToFloat(h: number): number {
  const sign = h & 0x8000 ? -1 : 1
  const exp = (h >> 10) & 0x1f
  const mant = h & 0x3ff
  if (exp === 0) return sign * mant * 2 ** -24
  if (exp === 0x1f) return mant ? NaN : sign * Infinity
  return sign * (1 + mant / 1024) * 2 ** (exp - 15)
}

describe('fetch-models f16 conversion', () => {
  it('converts floats to half precision', () => {
    expect(toHalf(1)).toBe(0x3c00)
    expect(toHalf(-2)).toBe(0xc000)
    expect(toHalf(0)).toBe(0)
    expect(toHalf(65504)).toBe(0x7bff) // largest half
    expect(toHalf(1e6)).toBe(0x7c00) // too big: Inf
    expect(halfToFloat(toHalf(0.1))).toBeCloseTo(0.1, 3)
    expect(halfToFloat(toHalf(1e-6))).toBeCloseTo(1e-6, 7) // subnormal
  })

  it('rewrites a safetensors file with F16 tensors at new offsets', () => {
    const out: Buffer = safetensorsToF16(safetensors({ b: [0.5, -1.25], a: [3, 4, 5] }))
    const len = Number(out.readBigUInt64LE(0))
    expect(len % 8).toBe(0)
    const header = JSON.parse(out.subarray(8, 8 + len).toString())
    const data = out.subarray(8 + len)
    expect(header.b).toEqual({ dtype: 'F16', shape: [2], data_offsets: [0, 4] })
    expect(header.a).toEqual({ dtype: 'F16', shape: [3], data_offsets: [4, 10] })
    expect(data.length).toBe(10)
    const read = (name: string): number[] => {
      const [s, e] = header[name].data_offsets
      return Array.from({ length: (e - s) / 2 }, (_, i) =>
        halfToFloat(data.readUInt16LE(s + i * 2))
      )
    }
    expect(read('b')).toEqual([0.5, -1.25])
    expect(read('a')).toEqual([3, 4, 5])
  })
})
