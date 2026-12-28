//! Reads the metadata header of a GGUF model file (the format llama.cpp, LM Studio and the
//! Hugging Face GGUF repos use). Only the key/value header is read, never the tensors, so a
//! 20 GB file costs a few kilobytes to a few megabytes of reading (the tokenizer arrays).

use std::io::{BufReader, Read, Seek};
use std::path::Path;

#[derive(Debug, Default, Clone, PartialEq, serde::Serialize)]
pub struct GgufInfo {
    pub version: u32,
    pub architecture: Option<String>,
    pub name: Option<String>,
    pub size_label: Option<String>,
    pub file_type: Option<String>,
    pub context_length: Option<u64>,
    /// `general.type` is "mmproj" (or the architecture is "clip"): a vision projector, not a chat model.
    pub projector: bool,
    pub split_count: Option<u32>,
    /// The file declares `<arch>.pooling_type`: an embedding model.
    pub pooling: bool,
    /// Where the weights came from, when the file says (`general.source.*`, `general.base_model.0.repo_url`).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub source_url: Option<String>,
}

const MAX_STRING: u64 = 16 << 20;
const MAX_KV: u64 = 100_000;

enum Value {
    Int(u64),
    Str(String),
    Other,
}

fn u32le(r: &mut impl Read) -> std::io::Result<u32> {
    let mut b = [0u8; 4];
    r.read_exact(&mut b)?;
    Ok(u32::from_le_bytes(b))
}

fn u64le(r: &mut impl Read) -> std::io::Result<u64> {
    let mut b = [0u8; 8];
    r.read_exact(&mut b)?;
    Ok(u64::from_le_bytes(b))
}

fn bad(msg: &str) -> std::io::Error {
    std::io::Error::new(std::io::ErrorKind::InvalidData, msg.to_string())
}

fn read_string<R: Read>(r: &mut R) -> std::io::Result<String> {
    let len = u64le(r)?;
    if len > MAX_STRING {
        return Err(bad("string too long"));
    }
    let mut buf = vec![0u8; len as usize];
    r.read_exact(&mut buf)?;
    Ok(String::from_utf8_lossy(&buf).into_owned())
}

fn skip<R: Read + Seek>(r: &mut BufReader<R>, n: u64) -> std::io::Result<()> {
    if n > i64::MAX as u64 {
        return Err(bad("skip too large"));
    }
    r.seek_relative(n as i64)
}

fn scalar_size(ty: u32) -> Option<u64> {
    match ty {
        0 | 1 | 7 => Some(1),
        2 | 3 => Some(2),
        4 | 5 | 6 => Some(4),
        10 | 11 | 12 => Some(8),
        _ => None,
    }
}

fn read_value<R: Read + Seek>(r: &mut BufReader<R>, ty: u32, keep: bool) -> std::io::Result<Value> {
    match ty {
        0 | 7 => { let mut b = [0u8; 1]; r.read_exact(&mut b)?; Ok(Value::Int(b[0] as u64)) }
        1 => { let mut b = [0u8; 1]; r.read_exact(&mut b)?; Ok(Value::Int((b[0] as i8).max(0) as u64)) }
        2 | 3 => { let mut b = [0u8; 2]; r.read_exact(&mut b)?; Ok(Value::Int(u16::from_le_bytes(b) as u64)) }
        4 => Ok(Value::Int(u32le(r)? as u64)),
        5 => Ok(Value::Int((u32le(r)? as i32).max(0) as u64)),
        6 => { u32le(r)?; Ok(Value::Other) }
        10 => Ok(Value::Int(u64le(r)?)),
        11 => Ok(Value::Int((u64le(r)? as i64).max(0) as u64)),
        12 => { u64le(r)?; Ok(Value::Other) }
        8 => {
            if keep {
                Ok(Value::Str(read_string(r)?))
            } else {
                let len = u64le(r)?;
                skip(r, len)?;
                Ok(Value::Other)
            }
        }
        9 => {
            let item = u32le(r)?;
            let count = u64le(r)?;
            if let Some(size) = scalar_size(item) {
                skip(r, size.checked_mul(count).ok_or_else(|| bad("array too large"))?)?;
            } else if item == 8 {
                for _ in 0..count {
                    let len = u64le(r)?;
                    if len > MAX_STRING {
                        return Err(bad("string too long"));
                    }
                    skip(r, len)?;
                }
            } else {
                for _ in 0..count.min(MAX_KV) {
                    read_value(r, item, false)?;
                }
            }
            Ok(Value::Other)
        }
        _ => Err(bad("unknown value type")),
    }
}

/// llama.cpp's `general.file_type` numbers (enum llama_ftype).
pub fn file_type_name(n: u64) -> Option<&'static str> {
    Some(match n {
        0 => "F32", 1 => "F16", 2 => "Q4_0", 3 => "Q4_1", 7 => "Q8_0", 8 => "Q5_0", 9 => "Q5_1",
        10 => "Q2_K", 11 => "Q3_K_S", 12 => "Q3_K_M", 13 => "Q3_K_L", 14 => "Q4_K_S", 15 => "Q4_K_M",
        16 => "Q5_K_S", 17 => "Q5_K_M", 18 => "Q6_K", 19 => "IQ2_XXS", 20 => "IQ2_XS", 21 => "Q2_K_S",
        22 => "IQ3_XS", 23 => "IQ3_XXS", 24 => "IQ1_S", 25 => "IQ4_NL", 26 => "IQ3_S", 27 => "IQ3_M",
        28 => "IQ2_S", 29 => "IQ2_M", 30 => "IQ4_XS", 31 => "IQ1_M", 32 => "BF16", 36 => "TQ1_0",
        37 => "TQ2_0", 38 => "MXFP4_MOE",
        _ => return None,
    })
}

pub fn read_header<R: Read + Seek>(source: R) -> std::io::Result<GgufInfo> {
    let mut r = BufReader::with_capacity(64 * 1024, source);
    let mut magic = [0u8; 4];
    r.read_exact(&mut magic)?;
    if &magic != b"GGUF" {
        return Err(bad("not a GGUF file"));
    }
    let version = u32le(&mut r)?;
    if !(2..=3).contains(&version) {
        return Err(bad("unsupported GGUF version"));
    }
    let _tensors = u64le(&mut r)?;
    let kv = u64le(&mut r)?;
    if kv > MAX_KV {
        return Err(bad("too many metadata keys"));
    }
    let mut info = GgufInfo { version, ..Default::default() };
    let mut contexts: Vec<(String, u64)> = Vec::new();
    let mut general_type = None;
    let mut sources: Vec<(String, String)> = Vec::new();
    for _ in 0..kv {
        let key = read_string(&mut r)?;
        let ty = u32le(&mut r)?;
        let keep = matches!(key.as_str(), "general.architecture" | "general.name" | "general.size_label" | "general.type"
            | "general.source.huggingface.repository" | "general.source.url" | "general.base_model.0.repo_url" | "general.repo_url" | "general.url");
        match (read_value(&mut r, ty, keep)?, key.as_str()) {
            (Value::Str(s), "general.architecture") => info.architecture = Some(s),
            (Value::Str(s), "general.name") => info.name = Some(s),
            (Value::Str(s), "general.size_label") => info.size_label = Some(s),
            (Value::Str(s), "general.type") => general_type = Some(s),
            (Value::Str(s), k) if k.starts_with("general.") && (k.contains("source") || k.ends_with("url")) => sources.push((k.to_string(), s)),
            (Value::Int(n), "general.file_type") => info.file_type = file_type_name(n).map(str::to_string),
            (Value::Int(n), "split.count") => info.split_count = Some(n as u32),
            (Value::Int(n), k) if k.ends_with(".context_length") => contexts.push((k.to_string(), n)),
            (_, k) if k.ends_with(".pooling_type") => info.pooling = true,
            _ => {}
        }
    }
    if let Some(arch) = &info.architecture {
        let want = format!("{arch}.context_length");
        info.context_length = contexts.iter().find(|(k, _)| *k == want).map(|(_, n)| *n);
    }
    for want in ["general.source.huggingface.repository", "general.source.url", "general.repo_url", "general.url", "general.base_model.0.repo_url"] {
        if let Some((_, v)) = sources.iter().find(|(k, _)| k == want) {
            info.source_url = Some(v.chars().take(300).collect());
            break;
        }
    }
    info.projector = general_type.as_deref() == Some("mmproj") || info.architecture.as_deref() == Some("clip");
    Ok(info)
}

pub fn read_file(path: &Path) -> std::io::Result<GgufInfo> {
    read_header(std::fs::File::open(path)?)
}

/// The quantization named in a file name, e.g. "UD-Q4_K_XL", "IQ2_M", "Q8_0", "BF16".
/// Dynamic quants (Unsloth "UD-", "_XL") are not visible in `general.file_type`, so the
/// name wins when it carries one.
pub fn quant_from_name(file: &str) -> Option<String> {
    let stem = file.strip_suffix(".gguf").unwrap_or(file);
    let stem = split_part(stem).map(|(base, _, _)| base).unwrap_or(stem);
    let upper = stem.to_ascii_uppercase();
    let tokens: Vec<&str> = upper.split(['-', '.']).collect();
    for (i, token) in tokens.iter().enumerate().rev() {
        let t = token.trim_matches('_');
        let quantish = (t.starts_with('Q') || t.starts_with("IQ") || t.starts_with("TQ"))
            && t.chars().nth(if t.starts_with('Q') { 1 } else { 2 }).is_some_and(|c| c.is_ascii_digit());
        let float = matches!(t, "F16" | "BF16" | "F32" | "FP16" | "MXFP4");
        if quantish || float {
            if i > 0 && tokens[i - 1] == "UD" {
                return Some(format!("UD-{t}"));
            }
            return Some(t.to_string());
        }
    }
    None
}

/// "name-00001-of-00003" -> ("name", 1, 3).
pub fn split_part(stem: &str) -> Option<(&str, u32, u32)> {
    let (rest, total) = stem.rsplit_once("-of-")?;
    let (base, part) = rest.rsplit_once('-')?;
    if part.len() != 5 || total.len() != 5 {
        return None;
    }
    Some((base, part.parse().ok()?, total.parse().ok()?))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    fn s(out: &mut Vec<u8>, text: &str) {
        out.extend((text.len() as u64).to_le_bytes());
        out.extend(text.as_bytes());
    }
    fn kv_str(out: &mut Vec<u8>, k: &str, v: &str) { s(out, k); out.extend(8u32.to_le_bytes()); s(out, v); }
    fn kv_u32(out: &mut Vec<u8>, k: &str, v: u32) { s(out, k); out.extend(4u32.to_le_bytes()); out.extend(v.to_le_bytes()); }

    fn header(kvs: impl FnOnce(&mut Vec<u8>) -> u64) -> Vec<u8> {
        let mut body = Vec::new();
        let n = kvs(&mut body);
        let mut out = b"GGUF".to_vec();
        out.extend(3u32.to_le_bytes());
        out.extend(7u64.to_le_bytes());
        out.extend(n.to_le_bytes());
        out.extend(body);
        out.extend([0xAB; 64]); // tensor info that must not be read
        out
    }

    #[test]
    fn reads_the_fields_the_models_table_shows_and_skips_tokenizer_arrays() {
        let bytes = header(|b| {
            kv_str(b, "general.architecture", "qwen3moe");
            kv_str(b, "general.name", "Qwen3.6 35B A3B");
            kv_str(b, "general.size_label", "35B-A3B");
            // a string array like tokenizer.ggml.tokens
            s(b, "tokenizer.ggml.tokens"); b.extend(9u32.to_le_bytes()); b.extend(8u32.to_le_bytes()); b.extend(3u64.to_le_bytes());
            for t in ["<s>", "hello", "world"] { s(b, t); }
            // a scalar array like tokenizer.ggml.scores
            s(b, "tokenizer.ggml.scores"); b.extend(9u32.to_le_bytes()); b.extend(6u32.to_le_bytes()); b.extend(3u64.to_le_bytes()); b.extend([0u8; 12]);
            kv_u32(b, "llama.context_length", 4096); // another architecture's key is ignored
            kv_u32(b, "qwen3moe.context_length", 262144);
            kv_u32(b, "general.file_type", 15);
            kv_u32(b, "qwen3moe.pooling_type", 0);
            s(b, "general.alignment"); b.extend(4u32.to_le_bytes()); b.extend(32u32.to_le_bytes());
            10
        });
        let info = read_header(Cursor::new(bytes)).unwrap();
        assert_eq!(info.architecture.as_deref(), Some("qwen3moe"));
        assert_eq!(info.name.as_deref(), Some("Qwen3.6 35B A3B"));
        assert_eq!(info.size_label.as_deref(), Some("35B-A3B"));
        assert_eq!(info.context_length, Some(262144));
        assert_eq!(info.file_type.as_deref(), Some("Q4_K_M"));
        assert!(!info.projector);
        assert!(info.pooling);
    }

    #[test]
    fn a_vision_projector_is_marked() {
        let bytes = header(|b| { kv_str(b, "general.architecture", "clip"); kv_str(b, "general.type", "mmproj"); 2 });
        assert!(read_header(Cursor::new(bytes)).unwrap().projector);
    }

    #[test]
    fn refuses_other_files_and_absurd_headers() {
        assert!(read_header(Cursor::new(b"PK\x03\x04rest".to_vec())).is_err());
        let mut huge = b"GGUF".to_vec();
        huge.extend(3u32.to_le_bytes()); huge.extend(0u64.to_le_bytes()); huge.extend(u64::MAX.to_le_bytes());
        assert!(read_header(Cursor::new(huge)).is_err());
        let truncated = header(|b| { kv_str(b, "general.architecture", "llama"); 5 });
        assert!(read_header(Cursor::new(truncated)).is_err());
    }

    #[test]
    fn quant_and_split_parts_from_file_names() {
        assert_eq!(quant_from_name("Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf").as_deref(), Some("UD-Q4_K_XL"));
        assert_eq!(quant_from_name("Qwen3.6-35B-A3B-UD-IQ2_M.gguf").as_deref(), Some("UD-IQ2_M"));
        assert_eq!(quant_from_name("gemma-3-12b-it-Q8_0-00001-of-00002.gguf").as_deref(), Some("Q8_0"));
        assert_eq!(quant_from_name("model.BF16.gguf").as_deref(), Some("BF16"));
        assert_eq!(quant_from_name("Qwen3-Embedding-4B.gguf"), None);
        assert_eq!(split_part("big-Q4_K_M-00002-of-00003"), Some(("big-Q4_K_M", 2, 3)));
        assert_eq!(split_part("plain-Q4_K_M"), None);
    }
}
