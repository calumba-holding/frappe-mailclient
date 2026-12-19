import { inject, type InjectionKey } from "vue";

type Typing = (threadId: string, active: boolean) => void;

export const typingKey: InjectionKey<Typing> = Symbol("mailclient:typing");

export function useTyping(): Typing {
  return inject(typingKey, () => {});
}
