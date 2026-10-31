/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** JSON array of {email, password, role}; local test accounts shown on the sign-in page. Unset in production. */
  readonly VITE_TEST_ACCOUNTS?: string;
}
