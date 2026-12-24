// Compile with Java 11 and the Android apksig library. Never execute uploaded code.
import com.android.apksig.ApkVerifier;
import com.android.apksig.internal.apk.AndroidBinXmlParser;
import java.io.File;
import java.nio.ByteBuffer;
import java.security.MessageDigest;
import java.util.zip.ZipFile;

public final class CheckPair {
    static final String APP = "com.huawei.aisf.voiceassistant";
    static final String NS = "http://schemas.android.com/apk/res/android";
    static String attr(AndroidBinXmlParser p, String name) throws Exception {
        String ns = name.equals("package") || name.equals("split") ? "" : NS;
        String found = null;
        for (int i = 0; i < p.getAttributeCount(); ++i) {
            if (!p.getAttributeName(i).equals(name) || !ns.equals(p.getAttributeNamespace(i))) continue;
            if (found != null) throw new IllegalArgumentException("duplicate");
            found = p.getAttributeValueType(i) == AndroidBinXmlParser.VALUE_TYPE_INT
                ? Integer.toString(p.getAttributeIntValue(i)) : p.getAttributeStringValue(i);
        }
        return found;
    }
    static String inspect(String path, String site, boolean test) throws Exception {
        var result = new ApkVerifier.Builder(new File(path)).build().verify();
        if (!result.isVerified() || result.getSignerCertificates().size() != 1 ||
            !(result.isVerifiedUsingV2Scheme() || result.isVerifiedUsingV3Scheme())) throw new Exception("signature");
        var cert = result.getSignerCertificates().get(0);
        var fp = new StringBuilder();
        for (byte x : MessageDigest.getInstance("SHA-256").digest(cert.getEncoded())) fp.append(String.format("%02x", x));
        try (ZipFile apk = new ZipFile(path)) {
            if (apk.stream().filter(e -> "AndroidManifest.xml".equals(e.getName())).count()!=1) throw new Exception("manifest");
            byte[] xml = apk.getInputStream(apk.getEntry("AndroidManifest.xml")).readNBytes(2097153);
            if (xml.length>2097152) throw new Exception("size");
            var p = new AndroidBinXmlParser(ByteBuffer.wrap(xml));
            String version = null, label = "";
            int entries = 0;
            boolean egyptLauncher = false;
            while (p.next() != AndroidBinXmlParser.EVENT_END_DOCUMENT) {
                if (p.getEventType()!=AndroidBinXmlParser.EVENT_START_ELEMENT) continue;
                if (p.getDepth()==1 && p.getName().equals("manifest")) {
                    if (!(test ? APP+".test" : APP).equals(attr(p,"package")) || attr(p,"split")!=null ||
                        attr(p,"sharedUserId")!=null || attr(p,"versionCodeMajor")!=null) throw new Exception("package");
                    String v=attr(p,"versionCode");
                    version=v==null ? "-" : v;
                    if (!version.matches("-|[0-9]{1,10}")) throw new Exception("version");
                    label=attr(p,"versionName");
                    if (label==null) label="";
                    if (!label.matches("[A-Za-z0-9._+\\-]{0,128}")) throw new Exception("versionName");
                }
                if (p.getDepth()==3 && p.getName().equals("activity")) {
                    String name=attr(p,"name");
                    if ((APP+".egypt.LauncherBootstrapActivity").equals(name) ||
                        ".egypt.LauncherBootstrapActivity".equals(name)) egyptLauncher=true;
                }
                if (p.getDepth()==2 && p.getName().equals("instrumentation")) {
                    String name=APP+".instrumentation."+(site.equals("EG") ? "EgyptUiInstrumentation" : "ExampleInstrumentedTest");
                    if (!name.equals(attr(p,"name")) || !APP.equals(attr(p,"targetPackage"))) throw new Exception("instrumentation");
                    ++entries;
                }
            }
            if (version==null || entries!=(test?1:0)) throw new Exception("target");
            if (!test && egyptLauncher != site.equals("EG")) throw new Exception("site");
            return fp.toString()+" "+version+" "+(label.isEmpty() ? "-" : label);
        }
    }
    public static void main(String[] args) throws Exception {
        System.out.println(inspect(args[1], args[0],false));
        System.out.println(inspect(args[2], args[0],true));
    }
}
