/** Lazy Firebase web adapter. The browser only keeps the provider session in memory. */

const SDK = "https://www.gstatic.com/firebasejs/13.5.1/";

/** Import the official modular SDK only after the visitor chooses an account action. */
function importSdk() {
  return Promise.all([import(SDK + "firebase-app.js"), import(SDK + "firebase-auth.js")]);
}

/** Initialize a Firebase app and expose only the account operations of the public page. */
export async function loadFirebase({ project, apiKey, returnUrl }, loadSdk = importSdk) {
  const [apps, sdk] = await loadSdk();
  const app = apps.initializeApp({ projectId: project, authDomain: `${project}.firebaseapp.com`, apiKey });
  const auth = sdk.initializeAuth(app, { persistence: sdk.inMemoryPersistence });
  auth.languageCode = "de";

  // Without a verified address there is no token, so the host never receives that sign-in.
  const token = (user) => (user.emailVerified ? user.getIdToken() : null);
  // The provider's hosted action pages link back here, to a fresh sign-in.
  const action = { url: returnUrl };

  return {
    async google() {
      const { user } = await sdk.signInWithPopup(auth, new sdk.GoogleAuthProvider(), sdk.browserPopupRedirectResolver);
      return token(user);
    },
    async password(email, password) {
      const { user } = await sdk.signInWithEmailAndPassword(auth, email, password);
      return token(user);
    },
    async register(email, password) {
      await sdk.createUserWithEmailAndPassword(auth, email, password);
    },
    sendVerification: () => sdk.sendEmailVerification(auth.currentUser, action),
    reset: (email) => sdk.sendPasswordResetEmail(auth, email, action),
    clear: () => sdk.signOut(auth),
  };
}
