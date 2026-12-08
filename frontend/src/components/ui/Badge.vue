<script setup lang="ts">
import { computed } from "vue";

type BadgeVariant = "solid" | "subtle" | "outline";
type BadgeTheme = "gray" | "blue" | "green" | "amber" | "red";

const props = withDefaults(
  defineProps<{
    label: string;
    variant?: BadgeVariant;
    theme?: BadgeTheme;
  }>(),
  {
    variant: "subtle",
    theme: "gray",
  },
);

const classes = computed<string>(() => {
  const palette: Record<BadgeTheme, Record<BadgeVariant, string>> = {
    gray: {
      solid: "bg-[#141413] text-white",
      subtle: "bg-[#f0f0ec] text-[#444440]",
      outline: "border border-[#d6d6d0] text-[#444440]",
    },
    blue: {
      solid: "bg-[#1d4ed8] text-white",
      subtle: "bg-[#eff6ff] text-[#1d4ed8]",
      outline: "border border-[#93c5fd] text-[#1d4ed8]",
    },
    green: {
      solid: "bg-[#15803d] text-white",
      subtle: "bg-[#f0fdf4] text-[#15803d]",
      outline: "border border-[#86efac] text-[#15803d]",
    },
    amber: {
      solid: "bg-[#b45309] text-white",
      subtle: "bg-[#fffbeb] text-[#b45309]",
      outline: "border border-[#fcd34d] text-[#b45309]",
    },
    red: {
      solid: "bg-[#b91c1c] text-white",
      subtle: "bg-[#fef2f2] text-[#b91c1c]",
      outline: "border border-[#fca5a5] text-[#b91c1c]",
    },
  };
  return palette[props.theme][props.variant];
});
</script>

<template>
  <span
    class="inline-flex items-center rounded px-1.5 py-0.5 text-[11px] font-medium leading-tight"
    :class="classes"
  >
    {{ props.label }}
  </span>
</template>
