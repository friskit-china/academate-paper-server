import {
  validatePassword,
  validateUsername,
} from "../account-validation.ts";

export type RegistrationDraft = Readonly<{
  username: string;
  password: string;
  passwordConfirmation: string;
}>;

export function validateRegistrationDraft(draft: RegistrationDraft): string | null {
  const usernameError = validateUsername(draft.username);
  if (usernameError !== null) return usernameError;
  const passwordError = validatePassword(draft.password);
  if (passwordError !== null) return passwordError;
  if (draft.password !== draft.passwordConfirmation) {
    return "两次输入的密码不一致。";
  }
  return null;
}
