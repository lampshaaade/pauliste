# iOS shortcut "Add to the party"

[Français](ios-shortcut.md)

On iPhone, a web app cannot appear in the **Share** menu of Spotify or Deezer. The shortcut fills that gap: it takes
the shared link and opens the party's page in Safari, which already knows the guest (same nickname, same tokens).

## Making it (once, on an iPhone: the host's or a friend's)

1. **Shortcuts** app → **+** → name the shortcut **Add to the party**.
2. Tap **ⓘ** (details) → turn on **Show in Share Sheet**. Accepted types: **URLs** and **Text** only.
3. Actions, in this order:
   1. **URL Encode**: *Shortcut Input*.
   2. **Text**: `https://pauliste.example.org/share?text=` followed by the *URL Encoded Text* variable.
   3. **Open URLs**: *Text*.
4. If there is no input: choose "Continue" (the shortcut then simply opens the page).
5. Share the shortcut → **Copy iCloud Link**.
6. Put this link in `IOS_SHORTCUT_URL` (`pauliste.env`) and restart `pauliste`. The guest page then shows it to
   iPhone users.

## For the guests

- Open the iCloud link → **Add Shortcut**.
- In Spotify, Deezer or YouTube: **Share** → **Add to the party**.
- The first time, iOS asks for permission to open `pauliste.example.org`: **Allow**.

> The shortcut opens Safari (which has the guest's cookies), not the home-screen icon. This is on purpose: the
> identity is the same on both sides, thanks to the icon's `?k=` link.
