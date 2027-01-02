import type { LocalModelMode as Mode, LocalModelWish } from "@t3tools/contracts";

export interface Asset {
  url: string;
  size: number;
  sha256: string;
}

// Where a setting's memory numbers come from: measured with this model and these
// arguments, calculated by llama.cpp without a run, or an estimate.
export type Evidence = "measured" | "calculated" | "estimate";

// Memory is in GiB. Free limits already include what stays free for the person.
export interface Setting {
  evidence: Evidence;
  ramGiB: number;
  freeRamGiB: number;
  freeVramGiB: number;
  /** Smallest card, when that is more than the free graphics memory needed. */
  cardGiB?: number;
  /** Let llama.cpp choose the split and keep this much of the card free. Without it, args fix the split. */
  fitMarginGiB?: number;
  args: readonly string[];
}

export interface LocalModel {
  id: string;
  abilities: readonly LocalModelWish[];
  license: "Apache-2.0";
  name: string;
  note?: string;
  context: number;
  /** Per mode, the setting with the most on the graphics card first. The first that fits starts. */
  settings: Record<Mode, readonly Setting[]>;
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

// The default maps the file, and Windows then pulls all of it into memory at start.
const unmapped = ["--load-mode", "none"] as const;

const sameInBothModes = (setting: Setting) => ({ room: [setting], full: [setting] });

/** A fixed split: the graphics memory it used plus the part of the card that stays free. */
function split(
  setting: Omit<Setting, "freeVramGiB" | "fitMarginGiB" | "cardGiB">,
  usedVramGiB: number,
  reserveGiB: number,
): Setting {
  return { ...setting, freeVramGiB: Math.round((usedVramGiB + reserveGiB) * 10) / 10 };
}

const moe = (layers: number) => [...unmapped, "--n-cpu-moe", String(layers)];

// The 17 and 24 layer runs were short, so their free RAM also counts the growth
// seen while the 10 layer run worked (1 GiB for Qwen3.6, 2 GiB for Qwen4).
const qwen4Splits = (reserve: number): Setting[] => [
  // 11.7 GiB graphics, 3.6 to 5.6 GiB RAM.
  split({ evidence: "measured", ramGiB: 15, freeRamGiB: 9.6, args: moe(10) }, 11.7, reserve),
  // 9.7 GiB graphics, 6.1 GiB RAM.
  split({ evidence: "measured", ramGiB: 15, freeRamGiB: 12.1, args: moe(17) }, 9.7, reserve),
  // 4.4 GiB graphics, 10 to 11.6 GiB RAM. Not run.
  split({ evidence: "calculated", ramGiB: 23, freeRamGiB: 15.5, args: moe(36) }, 4.4, reserve),
];

const qwen36Splits = (reserve: number, smallCardReserve: number): Setting[] => [
  // 11.0 GiB graphics, 3.7 to 4.7 GiB RAM.
  split({ evidence: "measured", ramGiB: 15, freeRamGiB: 8.7, args: moe(10) }, 11, reserve),
  // 9.1 GiB graphics, 6.0 GiB RAM.
  split({ evidence: "measured", ramGiB: 15, freeRamGiB: 11, args: moe(17) }, 9.1, reserve),
  // 7.0 GiB graphics, 7.2 GiB RAM, from the November trial. The split for an 8 GB card.
  split({ evidence: "measured", ramGiB: 15, freeRamGiB: 12.2, args: moe(24) }, 7, smallCardReserve),
  // 4.0 GiB graphics, 9.9 to 11.5 GiB RAM. Not run.
  split({ evidence: "calculated", ramGiB: 23, freeRamGiB: 15.5, args: moe(36) }, 4, reserve),
];

// 6.6 GiB graphics, 1.5 GiB RAM, from the November trial.
const qwen35WholeCard = (reserve: number) =>
  split({ evidence: "measured", ramGiB: 15, freeRamGiB: 6, args: [] }, 6.6, reserve);
// 3.9 GiB graphics with a peak of 4.2, 4.5 GiB RAM. The peak is the limit.
const qwen35BesideEditor = split(
  {
    evidence: "measured",
    ramGiB: 15,
    freeRamGiB: 8.5,
    args: [...unmapped, "--n-cpu-ffn", "99"],
  },
  4.2,
  0,
);

const qwen38 = "4af51b3542f775b0a8e4b310bfb3f17e01c306c9";
const qwen4 = "e1bd2361e113c6445bcacb4f1f9c8b99e46a2dda";
// First fitting model for the requested ability wins. Sources and trial limits in docs/fork/local-model.md.
// Free RAM = the most the model used + 4 GiB that stays free for the person.
export const models: LocalModel[] = [
  {
    name: "Qwen4 35B A3B · UD-IQ2_S",
    id: "qwen4-room",
    abilities: ["Coding"],
    license: "Apache-2.0",
    context: 65536,
    settings: { room: qwen4Splits(2), full: qwen4Splits(1) },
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
    name: "Qwen3.6 35B A3B · UD-IQ3_XXS",
    id: "qwen36-compact",
    abilities: ["Coding"],
    license: "Apache-2.0",
    note: "For first drafts of tests. Check the result.",
    context: 65536,
    settings: { room: qwen36Splits(1.5, 1.5), full: qwen36Splits(1, 0.5) },
    files: [
      weights(
        "Qwen3.6-35B-A3B-GGUF",
        "a483e9e6cbd595906af30beda3187c2663a1118c",
        "Qwen3.6-35B-A3B-UD-IQ3_XXS.gguf",
        13211155424,
        "9c964e657212fea1f24905dd7b0a89b82fd807d19fab0b41da14251b07b88fbe",
      ),
    ],
  },
  {
    name: "Qwen4 35B A3B · UD-IQ4_XS",
    id: "qwen4-full",
    abilities: ["Coding"],
    license: "Apache-2.0",
    context: 65536,
    // Never loaded, so every number here is an estimate. It stays below the measured
    // 35B models, which are suggested first. Once it is measured it can move up.
    settings: {
      room: [
        {
          evidence: "estimate",
          ramGiB: 31,
          freeRamGiB: 21,
          freeVramGiB: 9,
          fitMarginGiB: 2,
          args: unmapped,
        },
      ],
      full: [
        {
          evidence: "estimate",
          ramGiB: 31,
          freeRamGiB: 19,
          freeVramGiB: 7,
          cardGiB: 7.8,
          fitMarginGiB: 1,
          args: unmapped,
        },
      ],
    },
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
    name: "Qwen3.8 27B · UD-Q5_K_XL",
    id: "qwen38-large",
    abilities: ["Writing and questions", "Coding"],
    license: "Apache-2.0",
    note: "For longer documents on a large graphics card.",
    context: 65536,
    settings: sameInBothModes({
      evidence: "estimate",
      ramGiB: 31,
      freeRamGiB: 14,
      freeVramGiB: 20,
      cardGiB: 23.4,
      fitMarginGiB: 2,
      args: unmapped,
    }),
    files: [
      weights(
        "Qwen3.8-27B-GGUF",
        qwen38,
        "Qwen3.8-27B-UD-Q5_K_XL.gguf",
        20976962464,
        "a9c4a1d9f7298dfb00c95dd83241530bc07b141ee01ec6962cd31b39d746837c",
      ),
    ],
  },
  {
    name: "Qwen3.8 27B · UD-IQ3_XXS",
    id: "qwen38-compact",
    abilities: ["Writing and questions", "Coding"],
    license: "Apache-2.0",
    context: 32768,
    settings: sameInBothModes({
      evidence: "estimate",
      ramGiB: 15,
      freeRamGiB: 10,
      freeVramGiB: 10,
      cardGiB: 11.7,
      fitMarginGiB: 2,
      args: unmapped,
    }),
    files: [
      weights(
        "Qwen3.8-27B-GGUF",
        qwen38,
        "Qwen3.8-27B-UD-IQ3_XXS.gguf",
        10934860704,
        "c0b7c3038681ed2e3040456c1dd45f9858b6c2290bed172c70388a94874f3eee",
      ),
    ],
  },
  {
    name: "Qwen3.5 9B · Q4_K_M",
    id: "qwen35-small",
    note: "Small edits only. Models this size failed our coding trial. Check every change.",
    abilities: ["Writing and questions", "Coding"],
    license: "Apache-2.0",
    context: 65536,
    settings: {
      room: [qwen35WholeCard(1.5), qwen35BesideEditor],
      full: [qwen35WholeCard(0.5), qwen35BesideEditor],
    },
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
  {
    name: "Qwen3.5 4B · Q4_K_M",
    id: "qwen35-light",
    abilities: ["Writing and questions"],
    license: "Apache-2.0",
    note: "For short questions and drafts.",
    context: 32768,
    settings: sameInBothModes({
      evidence: "estimate",
      ramGiB: 15,
      freeRamGiB: 6,
      freeVramGiB: 3,
      cardGiB: 3.9,
      fitMarginGiB: 1.5,
      args: [],
    }),
    files: [
      weights(
        "Qwen3.5-4B-GGUF",
        "e87f176479d0855a907a41277aca2f8ee7a09523",
        "Qwen3.5-4B-Q4_K_M.gguf",
        2740937888,
        "00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4",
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
