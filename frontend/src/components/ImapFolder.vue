<script setup lang="ts">
import { computed, ref } from "vue";
import { useMailStore } from "@/stores/mail";
import type { ImapFolderName } from "@/client/types";
import ImapMailbox from "@/components/ImapMailbox.vue";

defineProps<{ folder: ImapFolderName }>();
const store = useMailStore();
const mailboxes = ref<InstanceType<typeof ImapMailbox>[]>([]);
defineExpose({ refresh: () => mailboxes.value.forEach((mailbox) => mailbox.refresh()) });
const accounts = computed(() => store.enabledAccounts.filter(
  (account) => account.enable_incoming && (!store.selectedAccount || store.selectedAccount === account.name),
));
</script>

<template>
  <main class="min-w-0 flex-1 overflow-y-auto bg-mc-canvas" :data-testid="`imap-${folder}`">
    <h1 class="hidden border-b border-mc-hairline px-6 py-4 text-[20px] mc-w-display tracking-tight md:block">
      {{ folder === "sent" ? "Sent" : "Spam" }}
    </h1>
    <p v-if="!accounts.length" class="p-6 text-sm text-mc-ink-mute">No incoming account selected.</p>
    <ImapMailbox
      v-for="account in accounts"
      ref="mailboxes"
      :key="account.name"
      :folder="folder"
      :account="account"
    />
  </main>
</template>
