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
      solid: "bg-mc-primary text-white",
      subtle: "bg-mc-canvas-soft text-mc-ink-mute border border-mc-hairline",
      outline: "border border-mc-hairline text-mc-ink-mute",
    },
    blue: {
      solid: "bg-mc-primary text-white",
      subtle: "bg-mc-primary-soft text-mc-primary",
      outline: "border border-mc-hairline-dark text-mc-primary",
    },
    green: {
      solid: "bg-mc-teal-deep text-white",
      subtle: "bg-mc-teal-soft text-mc-teal-deep",
      outline: "border border-mc-teal-mid text-mc-teal-deep",
    },
    amber: {
      solid: "bg-mc-violet-soft text-mc-primary",
      subtle: "bg-mc-violet-tint text-mc-primary border border-mc-violet-soft/60",
      outline: "border border-mc-violet-soft text-mc-primary",
    },
    red: {
      solid: "bg-mc-danger text-white",
      subtle: "bg-mc-danger-soft text-mc-danger",
      outline: "border border-mc-danger-border text-mc-danger",
    },
  };
  return palette[props.theme][props.variant];
});
</script>

<template>
  <span
    class="inline-flex items-center rounded-[4px] px-1.5 py-0.5 text-[11.5px] mc-w-display leading-tight"
    :class="classes"
  >
    {{ props.label }}
  </span>
</template>
