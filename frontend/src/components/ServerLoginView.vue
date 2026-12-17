<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { ArrowRight, KeyRound, Loader2, Mail, Server } from "lucide-vue-next";
import { MailApiError } from "@/client/api";
import { getPlatform, normalizeServerUrl } from "@/platform";
import { useMailStore } from "@/stores/mail";

const store = useMailStore();

const serverInput = ref<string>(store.serverUrl || "");
const username = ref<string>("");
const password = ref<string>("");
const otpCode = ref<string>("");
const twoFactorTmpId = ref<string | null>(null);
const twoFactorPrompt = ref<string>("");
const submitting = ref<boolean>(false);
const errorMessage = ref<string>("");

const isTwoFactorStep = computed<boolean>(() => twoFactorTmpId.value !== null);

const suggestedServers = computed<readonly string[]>(() => {
  const seen = new Set<string>();
  const list: string[] = [];
  for (const item of store.recentServerUrls) {
    const normalized = normalizeServerUrl(item);
    if (normalized && !seen.has(normalized)) {
      seen.add(normalized);
      list.push(normalized);
    }
  }
  return list.slice(0, 4);
});

onMounted(async () => {
  const saved = await getPlatform().getSavedServerUrl();
  if (saved) {
    serverInput.value = saved;
  }
});

function pickServer(url: string): void {
  serverInput.value = url;
  errorMessage.value = "";
}

function resetTwoFactor(): void {
  twoFactorTmpId.value = null;
  twoFactorPrompt.value = "";
  otpCode.value = "";
  errorMessage.value = "";
}

async function handleSubmit(): Promise<void> {
  errorMessage.value = "";
  const normalized = normalizeServerUrl(serverInput.value);
  if (!normalized) {
    errorMessage.value = "Enter a valid HTTPS Frappe server URL (or http://localhost for local dev).";
    return;
  }

  submitting.value = true;
  try {
    if (twoFactorTmpId.value) {
      if (!otpCode.value.trim()) {
        errorMessage.value = "Enter your verification code.";
        return;
      }
      await store.connectAndLogin(normalized, {
        tmpId: twoFactorTmpId.value,
        otp: otpCode.value.trim(),
      });
      return;
    }

    if (!username.value.trim() || !password.value) {
      errorMessage.value = "Enter your Frappe email and password.";
      return;
    }

    const result = await store.connectAndLogin(normalized, {
      usr: username.value.trim(),
      pwd: password.value,
    });
    if (result.status === "two_factor_required") {
      twoFactorTmpId.value = result.tmpId;
      twoFactorPrompt.value = result.prompt;
      otpCode.value = "";
    }
  } catch (err) {
    if (err instanceof MailApiError) {
      errorMessage.value = err.message;
    } else if (err instanceof Error) {
      errorMessage.value = err.message;
    } else {
      errorMessage.value = "Could not connect to the Frappe server.";
    }
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <div
    class="mc-hero-atmosphere flex h-screen w-screen flex-col text-white select-none"
    data-testid="desktop-login-view"
  >
    <div
      v-if="store.isNativeMac"
      class="h-[38px] w-full shrink-0"
      data-tauri-drag-region
    />

    <div class="flex flex-1 items-center justify-center p-6">
      <div class="w-full max-w-[420px] rounded-[16px] border border-mc-hairline bg-mc-canvas p-7 text-mc-ink shadow-mc-2">
        <div class="flex items-center gap-3.5">
          <div
            class="flex h-11 w-11 shrink-0 items-center justify-center rounded-[12px] bg-mc-primary text-mc-violet-soft"
          >
            <Mail class="h-5 w-5" />
          </div>
          <div>
            <h1 class="text-[20px] mc-w-display leading-[1.15] tracking-[-0.02em] text-mc-ink">
              Connect to Frappe Mail
            </h1>
            <p class="mt-0.5 text-[13px] text-mc-ink-mute">
              Sign in to your ERP server for mail, ToDos, and team notes.
            </p>
          </div>
        </div>

        <form class="mt-6 space-y-4" @submit.prevent="handleSubmit">
          <div>
            <label
              class="mb-1.5 flex items-center gap-1.5 text-[12.5px] mc-w-display text-mc-ink"
              for="mc-desktop-server"
            >
              <Server class="h-3.5 w-3.5 text-mc-ink-mute" />
              <span>Frappe Server</span>
            </label>
            <input
              id="mc-desktop-server"
              v-model="serverInput"
              type="text"
              autocomplete="url"
              spellcheck="false"
              :disabled="submitting || isTwoFactorStep"
              placeholder="https://erp.example.com"
              class="w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-3 py-2.5 text-[13.5px] text-mc-ink placeholder:text-mc-ink-faint focus:border-mc-primary focus:outline-none disabled:bg-mc-canvas-soft disabled:text-mc-ink-mute"
              data-testid="desktop-server-input"
            />
            <div v-if="suggestedServers.length > 0 && !isTwoFactorStep" class="mt-2 flex flex-wrap gap-1.5">
              <button
                v-for="url in suggestedServers"
                :key="url"
                type="button"
                class="rounded-[4px] border border-mc-hairline bg-mc-canvas-soft px-2 py-0.5 text-[11.5px] text-mc-ink-mute hover:border-mc-hairline-dark hover:text-mc-ink"
                @click="pickServer(url)"
              >
                {{ url.replace("https://", "").replace("http://", "") }}
              </button>
            </div>
          </div>

          <template v-if="!isTwoFactorStep">
            <div>
              <label class="mb-1.5 block text-[12.5px] mc-w-display text-mc-ink" for="mc-desktop-usr">
                Email or username
              </label>
              <input
                id="mc-desktop-usr"
                v-model="username"
                type="text"
                autocomplete="username"
                spellcheck="false"
                :disabled="submitting"
                placeholder="you@company.com"
                class="w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-3 py-2.5 text-[13.5px] text-mc-ink placeholder:text-mc-ink-faint focus:border-mc-primary focus:outline-none disabled:bg-mc-canvas-soft"
                data-testid="desktop-username-input"
              />
            </div>

            <div>
              <label class="mb-1.5 block text-[12.5px] mc-w-display text-mc-ink" for="mc-desktop-pwd">
                Password
              </label>
              <input
                id="mc-desktop-pwd"
                v-model="password"
                type="password"
                autocomplete="current-password"
                :disabled="submitting"
                placeholder="••••••••"
                class="w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-3 py-2.5 text-[13.5px] text-mc-ink placeholder:text-mc-ink-faint focus:border-mc-primary focus:outline-none disabled:bg-mc-canvas-soft"
                data-testid="desktop-password-input"
              />
            </div>
          </template>

          <template v-else>
            <div class="rounded-[8px] border border-mc-hairline bg-mc-canvas-soft p-3 text-[12.5px] text-mc-ink">
              {{ twoFactorPrompt }}
            </div>
            <div>
              <label
                class="mb-1.5 flex items-center gap-1.5 text-[12.5px] mc-w-display text-mc-ink"
                for="mc-desktop-otp"
              >
                <KeyRound class="h-3.5 w-3.5 text-mc-ink-mute" />
                <span>Verification code</span>
              </label>
              <input
                id="mc-desktop-otp"
                v-model="otpCode"
                type="text"
                inputmode="numeric"
                autocomplete="one-time-code"
                :disabled="submitting"
                placeholder="123456"
                class="w-full rounded-[6px] border border-mc-hairline bg-mc-canvas px-3 py-2.5 font-mono text-[14px] tracking-widest text-mc-ink focus:border-mc-primary focus:outline-none"
                data-testid="desktop-otp-input"
              />
            </div>
          </template>

          <div
            v-if="errorMessage"
            class="rounded-[8px] border border-mc-danger-border bg-mc-danger-soft px-3 py-2.5 text-[12.5px] text-mc-danger"
            role="alert"
            data-testid="desktop-login-error"
          >
            {{ errorMessage }}
          </div>

          <div class="flex items-center gap-2.5 pt-1">
            <button
              v-if="isTwoFactorStep"
              type="button"
              class="rounded-[8px] border border-mc-hairline-dark bg-mc-canvas px-4 py-2.5 text-[13px] mc-w-cap text-mc-ink hover:bg-mc-canvas-soft"
              :disabled="submitting"
              @click="resetTwoFactor"
            >
              Back
            </button>
            <button
              type="submit"
              :disabled="submitting"
              class="inline-flex flex-1 items-center justify-center gap-2 rounded-[8px] bg-mc-primary px-5 py-2.5 text-[14px] mc-w-strong leading-none text-white transition-colors hover:bg-mc-primary-deep disabled:opacity-60"
              data-testid="desktop-login-submit"
            >
              <Loader2 v-if="submitting" class="h-4 w-4 animate-spin" />
              <template v-else>
                <span>{{ isTwoFactorStep ? "Verify" : "Sign in" }}</span>
                <ArrowRight class="h-4 w-4" />
              </template>
            </button>
          </div>
        </form>
      </div>
    </div>
  </div>
</template>
