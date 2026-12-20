// Public configuration of the manager dashboard. Nothing here is a secret: the Supabase project URL and its
// publishable (anon) key are the same public values the iPhone app carries. Leave these defaults alone and put your
// values in web/config.local.js (untracked, same shape), which overrides them key by key. A secret or service-role
// key is refused at start.
export default {
  apiBaseURL: "http://localhost:8000",
  supabaseURL: "",
  supabasePublishableKey: "",
};
