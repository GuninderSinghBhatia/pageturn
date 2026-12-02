// Puts Ask's models in resources/models/, which the installer ships as <install folder>/models/
// next to the README.txt kept in git.
//
//   npm run fetch-models        (also runs before every `tauri build`)
//
// Which models, at which Hugging Face revision, and the weights' SHA-256 are read from
// src-tauri/src/rag/models.rs, so the app and the installer always agree. Files already there
// with the right checksum are kept; anything missing or damaged is downloaded again.
//
// The picture model (SigLIP, 813 MB as published) is shipped at half size: its weights are
// converted to f16 here (the app loads either as f32; vectors match Python's to a cosine of
// 0.9999). The converted file can't be checked against the published checksum, so a
// model.safetensors.source-sha256 file next to it records which download it came from.
import { createHash } from 'node:crypto'
import {
  createReadStream,
  createWriteStream,
  existsSync,
  mkdirSync,
  readFileSync,
  renameSync,
  rmSync,
  writeFileSync
} from 'node:fs'
import { join, dirname } from 'node:path'
import { Readable, Transform } from 'node:stream'
import { pipeline } from 'node:stream/promises'
import { fileURLToPath } from 'node:url'

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..')
const OUT = join(ROOT, 'resources', 'models')
const FILES = ['config.json', 'tokenizer.json', 'model.safetensors']
/** Models whose weights the installer ships as f16. */
const SHIP_F16 = new Set(['siglip-base-patch16-224'])
const SOURCE_SHA = 'model.safetensors.source-sha256'

/** float32 → IEEE half (round to nearest even), as its 16 bits. */
export function toHalf(value) {
  const f32 = new Float32Array([value])
  const bits = new Uint32Array(f32.buffer)[0]
  const sign = (bits >>> 16) & 0x8000
  const exp = (bits >>> 23) & 0xff
  let mant = bits & 0x7fffff
  if (exp === 0xff) return sign | 0x7c00 | (mant ? 0x200 : 0) // Inf / NaN
  let e = exp - 127 + 15
  if (e >= 0x1f) return sign | 0x7c00 // too big: Inf
  if (e <= 0) {
    if (e < -10) return sign // too small: 0
    mant |= 0x800000 // subnormal half
    const shift = 14 - e
    let half = mant >>> shift
    const rest = mant & ((1 << shift) - 1)
    const halfway = 1 << (shift - 1)
    if (rest > halfway || (rest === halfway && half & 1)) half += 1
    return sign | half
  }
  let half = (e << 10) | (mant >>> 13)
  const rest = mant & 0x1fff
  if (rest > 0x1000 || (rest === 0x1000 && half & 1)) half += 1 // may carry into the exponent: fine
  return sign | half
}

/** A safetensors file (Buffer) with every F32 tensor stored as F16; other tensors unchanged. */
export function safetensorsToF16(buf) {
  const headerLen = Number(buf.readBigUInt64LE(0))
  const header = JSON.parse(buf.subarray(8, 8 + headerLen).toString('utf8'))
  const data = buf.subarray(8 + headerLen)
  const names = Object.keys(header).filter((k) => k !== '__metadata__')
  names.sort((a, b) => header[a].data_offsets[0] - header[b].data_offsets[0])
  const parts = []
  const out = header.__metadata__ ? { __metadata__: header.__metadata__ } : {}
  let offset = 0
  for (const name of names) {
    const t = header[name]
    const [begin, end] = t.data_offsets
    let bytes = data.subarray(begin, end)
    let dtype = t.dtype
    if (dtype === 'F32') {
      const half = Buffer.alloc(bytes.length / 2)
      for (let i = 0; i < bytes.length / 4; i++)
        half.writeUInt16LE(toHalf(bytes.readFloatLE(i * 4)), i * 2)
      bytes = half
      dtype = 'F16'
    }
    out[name] = { dtype, shape: t.shape, data_offsets: [offset, offset + bytes.length] }
    parts.push(bytes)
    offset += bytes.length
  }
  let json = Buffer.from(JSON.stringify(out), 'utf8')
  const pad = (8 - (json.length % 8)) % 8 // keep the data 8-byte aligned
  json = Buffer.concat([json, Buffer.alloc(pad, 0x20)])
  const len = Buffer.alloc(8)
  len.writeBigUInt64LE(BigInt(json.length))
  return Buffer.concat([len, json, ...parts])
}

/** The `Spec { ... }` constants in models.rs. */
export function readSpecs(source) {
  const specs = []
  for (const [, body] of source.matchAll(/pub const \w+: Spec = Spec \{([\s\S]*?)\};/g)) {
    const field = (name) => body.match(new RegExp(`${name}: "([^"]+)"`))?.[1]
    const spec = {
      name: field('name'),
      repo: field('repo'),
      rev: field('rev'),
      sha256: field('weights_sha256')
    }
    if (Object.values(spec).some((v) => !v))
      throw new Error(`could not read a Spec in models.rs:\n${body}`)
    specs.push(spec)
  }
  if (specs.length === 0) throw new Error('no Spec constants found in models.rs')
  return specs
}

async function sha256Of(path) {
  const hash = createHash('sha256')
  await pipeline(createReadStream(path), hash)
  return hash.digest('hex')
}

async function download(url, dest, expectSha) {
  const res = await fetch(url, { headers: { 'User-Agent': 'PageTurn build' } })
  if (!res.ok) throw new Error(`${url}: HTTP ${res.status}`)
  const part = `${dest}.part`
  const hash = createHash('sha256')
  const tap = new Transform({
    transform(chunk, _enc, done) {
      hash.update(chunk)
      done(null, chunk)
    }
  })
  await pipeline(Readable.fromWeb(res.body), tap, createWriteStream(part))
  if (expectSha && hash.digest('hex') !== expectSha) {
    rmSync(part)
    throw new Error(`${url}: checksum mismatch`)
  }
  renameSync(part, dest)
}

async function main() {
  const specs = readSpecs(readFileSync(join(ROOT, 'src-tauri', 'src', 'rag', 'models.rs'), 'utf8'))
  for (const spec of specs) {
    const dir = join(OUT, spec.name)
    mkdirSync(dir, { recursive: true })
    for (const file of FILES) {
      const dest = join(dir, file)
      const sha = file === 'model.safetensors' ? spec.sha256 : null
      const f16 = sha && SHIP_F16.has(spec.name)
      const marker = join(dir, SOURCE_SHA)
      if (f16) {
        if (existsSync(dest) && existsSync(marker) && readFileSync(marker, 'utf8').trim() === sha)
          continue
      } else if (existsSync(dest) && (!sha || (await sha256Of(dest)) === sha)) continue
      const url = `https://huggingface.co/${spec.repo}/resolve/${spec.rev}/${file}`
      console.log(`fetch-models: downloading ${spec.name}/${file}`)
      if (!f16) {
        await download(url, dest, sha)
        continue
      }
      const full = join(dir, 'model.f32.safetensors')
      await download(url, full, sha)
      console.log(`fetch-models: converting ${spec.name} to f16`)
      writeFileSync(`${dest}.part`, safetensorsToF16(readFileSync(full)))
      renameSync(`${dest}.part`, dest)
      rmSync(full)
      writeFileSync(marker, `${sha}\n`)
    }
  }
  console.log(`fetch-models: ${specs.map((s) => s.name).join(', ')} ready in resources/models`)
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  main().catch((e) => {
    console.error(`fetch-models: ${e.message}`)
    process.exit(1)
  })
}
