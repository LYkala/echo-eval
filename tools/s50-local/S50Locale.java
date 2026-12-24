package local.s50;

import java.util.Locale;

/** Run as the adb shell user. Never reads app data or changes the caller's UID. */
public final class S50Locale {
    public static void main(String[] args) throws Exception {
        if (!Integer.valueOf(2000).equals(Class.forName("android.os.Process")
                .getMethod("myUid").invoke(null)) || args.length > 1) {
            throw new IllegalArgumentException("Run from adb shell");
        }
        Object am = Class.forName("android.app.ActivityManager").getMethod("getService").invoke(null);
        Class<?> service = Class.forName("android.app.IActivityManager");
        Class<?> configuration = Class.forName("android.content.res.Configuration");
        Class<?> locales = Class.forName("android.os.LocaleList");
        Object config = service.getMethod("getConfiguration").invoke(am);
        if (args.length == 1) {
            String tags = args[0];
            if (tags.length() > 512 || !tags.matches("[a-zA-Z0-9,-]+")) {
                throw new IllegalArgumentException("Invalid locale list");
            }
            for (String tag : tags.split(",", -1)) {
                new Locale.Builder().setLanguageTag(tag).build();
            }
            Object list = locales.getMethod("forLanguageTags", String.class).invoke(null, tags);
            if (!tags.equals(locales.getMethod("toLanguageTags").invoke(list))) {
                throw new IllegalArgumentException("Locale conversion is not reversible");
            }
            configuration.getMethod("setLocales", locales).invoke(config, list);
            configuration.getField("userSetLocale").setBoolean(config, true);
            service.getMethod("updateConfiguration", configuration).invoke(am, config);
        }
        Object current = service.getMethod("getConfiguration").invoke(am);
        Object actual = configuration.getMethod("getLocales").invoke(current);
        System.out.println("S50_LOCALES=" + locales.getMethod("toLanguageTags").invoke(actual));
    }
}
