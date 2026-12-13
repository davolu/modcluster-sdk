/** Parses the 28-byte header of a native 4-bit .cr4 / .cr4g file (same layout as mc_cr4_parse_header). */
export interface Cr4Header {
  grouped: boolean;
  vocab_size: number;
  d_model: number;
  n_layers: number;
  d_inner: number;
  d_state: number;
  dt_rank: number;
}

export function parseCr4Header(bytes: Uint8Array): Cr4Header {
  if (bytes.length < 28 || bytes[0] !== 67 || bytes[1] !== 82 || bytes[2] !== 52 || (bytes[3] !== 71 && bytes[3] !== 1)) {
    throw new Error("not a valid cr4 file");
  }
  const dv = new DataView(bytes.buffer, bytes.byteOffset, 28);
  const u = (o: number) => dv.getUint32(o, true);
  const h = { grouped: bytes[3] === 71, vocab_size: u(4), d_model: u(8), n_layers: u(12), d_inner: u(16), d_state: u(20), dt_rank: u(24) };
  if (!h.vocab_size || !h.d_model || !h.n_layers) throw new Error("not a valid cr4 file");
  return h;
}
