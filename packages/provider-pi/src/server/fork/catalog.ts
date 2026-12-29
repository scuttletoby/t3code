import type { LocalModelMode as Mode } from "@t3tools/contracts";

export interface Asset {
  url: string;
  size: number;
  sha256: string;
}

export interface LocalModel {
  id: string;
  mode: Mode | "both";
  freeRamGiB: number;
  freeVramMiB: number;
  marginMiB: number;
  name: string;
  note?: string;
  ramGiB: number;
  vramMiB: number;
  context: number;
  args: string[];
  files: Asset[];
}

function weights(
  repo: string,
  revision: string,
  file: string,
  size: number,
  sha256: string,
): Asset {
  return {
    url: `https://huggingface.co/unsloth/${repo}/resolve/${revision}/${file}`,
    size,
    sha256,
  };
}

const qwen4 = "e1bd2361e113c6445bcacb4f1f9c8b99e46a2dda";
// Conservative admission limits pending hardware measurements. --fit may
// move more layers into RAM, so leave a host reserve as well as a GPU margin.
export const models: LocalModel[] = [
  {
    name: "Qwen4 35B A3B · UD-IQ2_S",
    id: "qwen4-room",
    mode: "room",
    ramGiB: 31,
    vramMiB: 8000,
    freeRamGiB: 17,
    freeVramMiB: 6144,
    marginMiB: 2048,
    context: 65536,
    args: [],
    files: [
      weights(
        "Qwen4-35B-A3B-GGUF",
        qwen4,
        "UD-IQ2_S/Qwen4-35B-A3B-UD-IQ2_S-00001-of-00002.gguf",
        14020075616,
        "b3564a9210e118b22a3062d741ab28a8e1038f6a94ae9b8e0ae3217cb368f8c4",
      ),
      weights(
        "Qwen4-35B-A3B-GGUF",
        qwen4,
        "UD-IQ2_S/Qwen4-35B-A3B-UD-IQ2_S-00002-of-00002.gguf",
        11520258240,
        "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4",
      ),
    ],
  },
  {
    name: "Qwen4 35B A3B · UD-IQ4_XS",
    id: "qwen4-full",
    mode: "full",
    freeRamGiB: 19,
    freeVramMiB: 7168,
    marginMiB: 1024,
    ramGiB: 31,
    vramMiB: 8000,
    context: 65536,
    args: [],
    files: [
      weights(
        "Qwen4-35B-A3B-GGUF",
        qwen4,
        "UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf",
        20516282464,
        "9ac1d6d207656af457571f7acd06896f0af1a71c40cd14ea1c99d2c1d2bd1832",
      ),
      weights(
        "Qwen4-35B-A3B-GGUF",
        qwen4,
        "UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf",
        11520258240,
        "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4",
      ),
    ],
  },
  {
    name: "Qwen3.5 9B · Q4_K_M",
    id: "qwen35-small",
    note: "For small, simple changes only.",
    mode: "both",
    freeRamGiB: 9,
    freeVramMiB: 3584,
    marginMiB: 1536,
    ramGiB: 15,
    vramMiB: 4000,
    context: 32768,
    args: [],
    files: [
      weights(
        "Qwen3.5-9B-GGUF",
        "3885219b6810b007914f3a7950a8d1b469d598a5",
        "Qwen3.5-9B-Q4_K_M.gguf",
        5680522464,
        "03b74727a860a56338e042c4420bb3f04b2fec5734175f4cb9fa853daf52b7e8",
      ),
    ],
  },
];

export const piVersion = "1.12.0";
const pi = `https://github.com/earendil-works/pi/releases/download/v${piVersion}`;
const llama = "https://github.com/ggml-org/llama.cpp/releases/download/b13368";
const rg = "https://github.com/BurntSushi/ripgrep/releases/download/16.0.0/ripgrep-16.0.0-x86_64";
const fd = "https://github.com/sharkdp/fd/releases/download/v10.5.2/fd-v10.5.2-x86_64";
export const archives = {
  win32: [
    {
      destination: "pi",
      url: `${pi}/pi-windows-x64.zip`,
      size: 62104500,
      sha256: "e5a6085dabaeb534bf3893efab2976c56513dc14b61434e8e70c62af624950ee",
    },
    {
      destination: "server",
      url: `${llama}/llama-b13368-bin-win-cuda-12.4-x64.zip`,
      size: 389543210,
      sha256: "3295675782a69300436556f588fc56c3bd09200c6c9a259aca1114c0bcd56654",
    },
    {
      destination: "server",
      url: `${llama}/cudart-llama-bin-win-cuda-12.4-x64.zip`,
      size: 391443627,
      sha256: "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6",
    },
    {
      destination: "tools",
      url: `${rg}-pc-windows-msvc.zip`,
      size: 1782487,
      sha256: "f418ae83e63046a94a7b5f3a44bf3a169f66e689164856ecee02547131c73931",
    },
    {
      destination: "tools",
      url: `${fd}-pc-windows-msvc.zip`,
      size: 1564536,
      sha256: "7edac75ef96b7e9a01ebb251a21ee86ea365a09adcfb865f1ec3346a906153b6",
    },
  ],
  linux: [
    {
      destination: "pi",
      url: `${pi}/pi-linux-x64.tar.gz`,
      size: 59087655,
      sha256: "993e539ef8b49a0b90e6ea2bf343521af1f340917e4bbeef66c30b71711a0966",
    },
    {
      destination: "server",
      url: `${llama}/llama-b13368-bin-ubuntu-cuda-12.8-x64.tar.gz`,
      size: 242645820,
      sha256: "ded84158a9ea5af84349398dee449a17ab266584a2aa77ddfd1cf8dd7729cf82",
    },
    {
      destination: "server",
      url: `${llama}/cudart-llama-b13368-bin-ubuntu-cuda-12.8-x64.tar.gz`,
      size: 594379620,
      sha256: "c9bd3c9415eecbd5295e160845264d153e6715977be83b3469130d2900f5bc22",
    },
    {
      destination: "tools",
      url: `${rg}-unknown-linux-musl.tar.gz`,
      size: 2230229,
      sha256: "54268ab4643c00a290a29b0086066d64b3f56236dd805ec64629a86f9bd29fd0",
    },
    {
      destination: "tools",
      url: `${fd}-unknown-linux-musl.tar.gz`,
      size: 1798931,
      sha256: "7e2d07fa2b8807642aaec67b7e2972a9fbe4db26fcb340a7372392db42b26694",
    },
  ],
} as const;
