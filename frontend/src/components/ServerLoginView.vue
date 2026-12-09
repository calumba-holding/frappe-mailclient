<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { ArrowRight, KeyRound, Loader2, Mail, Server } from "lucide-vue-next";
import { MailApiError } from "@/client/api";
import { getPlatform, normalizeServerUrl } from "@/platform";
import { useMailStore } from "@/stores/mail";

const store = useMailStore();

const serverInput = ref<string>(store.serverUrl || "https://erp.cyberheld.at");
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
    errorMessage.value = "Enter a valid Frappe server URL, such as https://erp.cyberheld.at.";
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
    class="flex h-screen w-screen flex-col bg-[#f6f6f3] text-[#141413] select-none"
    data-testid="desktop-login-view"
  >
    <div
      v-if="store.isNativeMac"
      class="h-[38px] w-full shrink-0"
      data-tauri-drag-region
    />

    <div class="flex flex-1 items-center justify-center p-6">
      <div class="w-full max-w-[400px] rounded-xl border border-[#e5e5e0] bg-white p-6 shadow-sm">
        <div class="flex items-center gap-3">
          <div
            class="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-[#e5e5e0] bg-[#f6f6f3]"
          >
            <Mail class="h-5 w-5 text-[#1d4ed8]" />
          </div>
          <div>
            <h1 class="text-[16px] font-semibold tracking-tight text-[#141413]">
              Connect to Frappe Mail
            </h1>
            <p class="text-[12px] text-[#5c5c57]">
              Sign in to your ERP server for mail, ToDos, and team notes.
            </p>
          </div>
        </div>

        <form class="mt-5 space-y-3.5" @submit.prevent="handleSubmit">
          <div>
            <label
              class="mb-1 flex items-center gap-1.5 text-[12px] font-medium text-[#444440]"
              for="mc-desktop-server"
            >
              <Server class="h-3.5 w-3.5 text-[#7a7a74]" />
              <span>Frappe Server</span>
            </label>
            <input
              id="mc-desktop-server"
              v-model="serverInput"
              type="text"
              autocomplete="url"
              spellcheck="false"
              :disabled="submitting || isTwoFactorStep"
              placeholder="https://erp.cyberheld.at"
              class="w-full rounded-md border border-[#d6d6d0] bg-white px-3 py-2 text-[13px] text-[#141413] placeholder:text-[#9a9a94] focus:border-[#1d4ed8] focus:outline-none disabled:bg-[#f6f6f3] disabled:text-[#7a7a74]"
              data-testid="desktop-server-input"
            />
            <div v-if="suggestedServers.length > 0 && !isTwoFactorStep" class="mt-1.5 flex flex-wrap gap-1.5">
              <button
                v-for="url in suggestedServers"
                :key="url"
                type="button"
                class="rounded border border-[#e5e5e0] bg-[#f6f6f3] px-2 py-0.5 text-[11px] text-[#444440] hover:border-[#cfcfc8] hover:text-[#141413]"
                @click="pickServer(url)"
              >
                {{ url.replace("https://", "").replace("http://", "") }}
              </button>
            </div>
          </div>

          <template v-if="!isTwoFactorStep">
            <div>
              <label class="mb-1 block text-[12px] font-medium text-[#444440]" for="mc-desktop-usr">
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
                class="w-full rounded-md border border-[#d6d6d0] bg-white px-3 py-2 text-[13px] text-[#141413] placeholder:text-[#9a9a94] focus:border-[#1d4ed8] focus:outline-none disabled:bg-[#f6f6f3]"
                data-testid="desktop-username-input"
              />
            </div>

            <div>
              <label class="mb-1 block text-[12px] font-medium text-[#444440]" for="mc-desktop-pwd">
                Password
              </label>
              <input
                id="mc-desktop-pwd"
                v-model="password"
                type="password"
                autocomplete="current-password"
                :disabled="submitting"
                placeholder="••••••••"
                class="w-full rounded-md border border-[#d6d6d0] bg-white px-3 py-2 text-[13px] text-[#141413] placeholder:text-[#9a9a94] focus:border-[#1d4ed8] focus:outline-none disabled:bg-[#f6f6f3]"
                data-testid="desktop-password-input"
              />
            </div>
          </template>

          <template v-else>
            <div class="rounded-md border border-[#e5e5e0] bg-[#fafaf8] p-3 text-[12px] text-[#444440]">
              {{ twoFactorPrompt }}
            </div>
            <div>
              <label
                class="mb-1 flex items-center gap-1.5 text-[12px] font-medium text-[#444440]"
                for="mc-desktop-otp"
              >
                <KeyRound class="h-3.5 w-3.5 text-[#7a7a74]" />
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
                class="w-full rounded-md border border-[#d6d6d0] bg-white px-3 py-2 font-mono text-[14px] tracking-widest text-[#141413] focus:border-[#1d4ed8] focus:outline-none"
                data-testid="desktop-otp-input"
              />
            </div>
          </template>

          <div
            v-if="errorMessage"
            class="rounded-md border border-[#fecaca] bg-[#fef2f2] px-3 py-2 text-[12px] text-[#991b1b]"
            role="alert"
            data-testid="desktop-login-error"
          >
            {{ errorMessage }}
          </div>

          <div class="flex items-center gap-2 pt-1">
            <button
              v-if="isTwoFactorStep"
              type="button"
              class="rounded-md border border-[#d6d6d0] bg-white px-3 py-2 text-[12.5px] font-medium text-[#444440] hover:bg-[#f6f6f3]"
              :disabled="submitting"
              @click="resetTwoFactor"
            >
              Back
            </button>
            <button
              type="submit"
              :disabled="submitting"
              class="inline-flex flex-1 items-center justify-center gap-1.5 rounded-md bg-[#141413] px-3.5 py-2 text-[13px] font-medium text-white hover:bg-[#2a2a28] disabled:opacity-60"
              data-testid="desktop-login-submit"
            >
              <Loader2 v-if="submitting" class="h-4 w-4 animate-spin" />
              <template v-else>
                <span>{{ isTwoFactorStep ? "Verify" : "Sign in" }}</span>
                <ArrowRight class="h-3.5 w-3.5" />
              </template>
            </button>
          </div>
        </form>
      </div>
    </div>
  </div>
</template>
