// QR Model 2, byte mode, level M. Each row gives the block count, parity
// bytes per block and alignment centres for one version.
const versions = [
  [1, 10], [1, 16, 6, 18], [1, 26, 6, 22], [2, 18, 6, 26], [2, 24, 6, 30],
  [4, 16, 6, 34], [4, 18, 6, 22, 38], [4, 22, 6, 24, 42], [5, 22, 6, 26, 46],
  [5, 26, 6, 28, 50], [5, 30, 6, 30, 54], [8, 22, 6, 32, 58], [9, 22, 6, 34, 62],
  [9, 24, 6, 26, 46, 66], [10, 24, 6, 26, 48, 70],
];

function multiply(a: number, b: number) {
  let product = 0;
  while (b) {
    if (b & 1) product ^= a;
    a = (a << 1) ^ (a & 128 ? 0x11d : 0);
    b >>= 1;
  }
  return product;
}

function codewords(bytes: Uint8Array, version: number, total: number) {
  const [blocks, parity] = versions[version - 1];
  const capacity = total - blocks * parity;
  const data = new Uint8Array(capacity);
  let bit = 0;
  function write(value: number, count: number) {
    for (let i = count - 1; i >= 0; i--, bit++)
      data[bit >> 3] |= ((value >> i) & 1) << (7 - bit % 8);
  }
  write(4, 4);
  write(bytes.length, version < 10 ? 8 : 16);
  for (const b of bytes) write(b, 8);
  write(0, 4);
  for (let i = bit / 8, pad = 0xec; i < capacity; i++, pad ^= 0xfd) data[i] = pad;

  // Reed-Solomon generator, then polynomial division in GF(256).
  const generator = [1];
  for (let i = 0, root = 1; i < parity; i++, root = multiply(root, 2)) {
    generator.push(0);
    for (let j = i + 1; j > 0; j--) generator[j] ^= multiply(generator[j - 1], root);
  }
  const result: number[] = [];
  const groups: Uint8Array[] = [];
  const short = Math.floor(capacity / blocks);
  for (let i = 0, offset = 0; i < blocks; i++) {
    const length = short + Number(i >= blocks - capacity % blocks);
    const block = new Uint8Array(length + parity);
    const chunk = data.subarray(offset, offset + length);
    offset += length;
    block.set(chunk);
    for (let j = 0; j < length; j++) {
      const factor = block[j];
      for (let k = 0; k <= parity; k++) block[j + k] ^= multiply(factor, generator[k]);
    }
    block.set(chunk);
    groups.push(block);
  }
  // Interleave the data columns (longer blocks last), then the parity columns.
  for (let i = 0; i <= short; i++)
    for (const block of groups) if (i < block.length - parity) result.push(block[i]);
  for (let i = parity; i > 0; i--)
    for (const block of groups) result.push(block[block.length - i]);
  return result;
}

const masks = [
  (x: number, y: number) => (x + y) % 2,
  (_x: number, y: number) => y % 2,
  (x: number) => x % 3,
  (x: number, y: number) => (x + y) % 3,
  (x: number, y: number) => (Math.floor(x / 3) + Math.floor(y / 2)) % 2,
  (x: number, y: number) => x * y % 2 + x * y % 3,
  (x: number, y: number) => (x * y % 2 + x * y % 3) % 2,
  (x: number, y: number) => ((x + y) % 2 + x * y % 3) % 2,
];

function penalty(grid: number[][]) {
  const n = grid.length;
  let score = 0, dark = 0;
  function line(values: number[]) {
    const runs = [0];
    for (const v of values) {
      if (v !== (runs.length - 1) % 2) runs.push(0);
      runs[runs.length - 1]++;
    }
    for (const run of runs) if (run >= 5) score += run - 2;
    // Finder-like 1:1:3:1:1 runs with four units of light on either side.
    if (runs.length % 2 === 0) runs.push(0);
    runs[0] += n;
    runs[runs.length - 1] += n;
    for (let i = 1; i + 5 < runs.length; i += 2) {
      const w = runs[i];
      if (runs[i+1] !== w || runs[i+2] !== 3*w || runs[i+3] !== w || runs[i+4] !== w) continue;
      if (runs[i-1] >= 4*w && runs[i+5] >= w) score += 40;
      if (runs[i+5] >= 4*w && runs[i-1] >= w) score += 40;
    }
  }
  for (let y = 0; y < n; y++) {
    line(grid[y]);
    line(grid.map(row => row[y]));
    for (let x = 0; x < n; x++) {
      const v = grid[y][x];
      dark += v;
      if (x && y && v === grid[y][x-1] && v === grid[y-1][x] && v === grid[y-1][x-1]) score += 3;
    }
  }
  return score + 10 * Math.floor(Math.abs(20 * dark - 10 * n * n) / (n * n));
}

function bch(value: number, shift: number, polynomial: number) {
  let remainder = value << shift;
  for (let i = 5; i >= 0; i--)
    if (remainder & (1 << (i + shift))) remainder ^= polynomial << i;
  return (value << shift) | remainder;
}

export function phoneQr(text: string) {
  const bytes = new TextEncoder().encode(text);
  for (let version = 1; version <= versions.length; version++) {
    const [blocks, parity, ...centres] = versions[version - 1];
    const n = 17 + 4 * version;
    const grid = Array.from({length: n}, () => Array<number>(n).fill(-1));
    function target(cx: number, cy: number, radius: number) {
      for (let y = Math.max(0, cy-radius); y <= Math.min(n-1, cy+radius); y++)
        for (let x = Math.max(0, cx-radius); x <= Math.min(n-1, cx+radius); x++) {
          const d = Math.max(Math.abs(x-cx), Math.abs(y-cy));
          grid[y][x] = Number(radius === 2 ? d !== 1 : d !== 4 && d !== 2);
        }
    }
    for (let i = 0; i < n; i++) grid[i][6] = grid[6][i] = 1 - i % 2;
    target(3, 3, 4);
    target(n-4, 3, 4);
    target(3, n-4, 4);
    for (const y of centres) for (const x of centres) {
      if ((x === 6 && (y === 6 || y === n-7)) || (x === n-7 && y === 6)) continue;
      target(x, y, 2);
    }
    if (version >= 7) {
      const encoded = bch(version, 12, 0x1f25);
      for (let i = 0; i < 18; i++) {
        const a = n-11 + i%3, b = Math.floor(i/3);
        grid[a][b] = grid[b][a] = (encoded >> i) & 1;
      }
    }
    function format(mask: number) {
      const encoded = bch(mask, 10, 0x537) ^ 0x5412; // M has level bits 00.
      for (let i = 0; i < 15; i++) {
        const v = (encoded >> i) & 1;
        if (i < 8) grid[i < 6 ? i : i+1][8] = grid[8][n-1-i] = v;
        else grid[8][i === 8 ? 7 : 14-i] = grid[n-15+i][8] = v;
      }
      grid[n-8][8] = 1;
    }
    format(0);
    const total = Math.floor(grid.flat().filter(v => v === -1).length / 8);
    if (bytes.length + (version < 10 ? 2 : 3) > total - blocks * parity) continue;

    const words = codewords(bytes, version, total);
    const cells: [number, number, number][] = [];
    let up = true;
    for (let right = n-1; right > 0; right -= 2, up = !up) {
      if (right === 6) right--;
      for (let row = 0; row < n; row++) for (let x = right; x >= right-1; x--) {
        const y = up ? n-1-row : row;
        if (grid[y][x] !== -1) continue;
        const i = cells.length;
        cells.push([x, y, (words[i >> 3] >> (7 - i%8)) & 1]);
      }
    }
    let best = Infinity, path = '';
    masks.forEach((mask, index) => {
      format(index);
      for (const [x, y, v] of cells) grid[y][x] = v ^ Number(mask(x, y) === 0);
      const score = penalty(grid);
      if (score >= best) return;
      best = score;
      path = '';
      grid.forEach((row, y) => {
        for (let x = 0; x < n;) {
          if (!row[x]) { x++; continue; }
          const start = x;
          while (row[x]) x++;
          path += `M${start+4} ${y+4}h${x-start}v1H${start+4}z`;
        }
      });
    });
    return { size: n + 8, path };
  }
  throw new RangeError('The link is too long for a code.');
}
