package dev.geoverse.bench;

import java.io.ByteArrayOutputStream;
import java.io.DataOutputStream;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;

final class OsmCanonical {
    private final List<byte[]> identities = new ArrayList<>();
    private final List<byte[]> contents = new ArrayList<>();

    void add(String type, Long id, byte[] geometry, Double xmin, Double ymin, Double xmax, Double ymax, Map<?, ?> tags, boolean content) {
        try {
            ByteArrayOutputStream identityBytes = new ByteArrayOutputStream();
            DataOutputStream identity = new DataOutputStream(identityBytes);
            text(identity, type); if (id == null) identity.writeByte(0); else { identity.writeByte(1); identity.writeLong(id); }
            identities.add(identityBytes.toByteArray());
            if (!content) return;
            ByteArrayOutputStream rowBytes = new ByteArrayOutputStream(); DataOutputStream row = new DataOutputStream(rowBytes);
            row.write("OSM1".getBytes(StandardCharsets.US_ASCII)); row.write(identityBytes.toByteArray()); nullable(row, geometry);
            boolean bboxNull = xmin == null && ymin == null && xmax == null && ymax == null;
            row.writeByte(bboxNull ? 0 : 1);
            if (!bboxNull) { number(row, xmin); number(row, ymin); number(row, xmax); number(row, ymax); }
            if (tags == null) row.writeByte(0); else {
                row.writeByte(1); row.writeLong(tags.size());
                List<Map.Entry<?, ?>> entries = new ArrayList<>(tags.entrySet());
                entries.sort((a, b) -> Arrays.compareUnsigned(utf8(a.getKey()), utf8(b.getKey())));
                byte[] previous = null;
                for (var entry : entries) {
                    byte[] key = utf8(entry.getKey());
                    if (previous != null && Arrays.equals(previous, key)) throw new IllegalArgumentException("duplicate tag key");
                    text(row, string(entry.getKey()));
                    text(row, string(entry.getValue())); previous = key;
                }
            }
            contents.add(rowBytes.toByteArray());
        } catch (java.io.IOException impossible) { throw new AssertionError(impossible); }
    }

    String identityHash() { return hash(identities); }
    String contentHash() { return contents.isEmpty() ? "" : hash(contents); }
    private static String hash(List<byte[]> values) {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256"); values.sort(Arrays::compareUnsigned);
            for (byte[] value : values) { updateLong(digest, value.length); digest.update(value); }
            return HexFormat.of().formatHex(digest.digest());
        } catch (java.security.NoSuchAlgorithmException impossible) { throw new AssertionError(impossible); }
    }
    private static void text(DataOutputStream out, String value) throws java.io.IOException { nullable(out, value == null ? null : value.getBytes(StandardCharsets.UTF_8)); }
    private static void nullable(DataOutputStream out, byte[] value) throws java.io.IOException { out.writeByte(value == null ? 0 : 1); if (value != null) { out.writeLong(value.length); out.write(value); } }
    private static void number(DataOutputStream out, Double value) throws java.io.IOException {
        out.writeByte(value == null ? 0 : 1); if (value == null) return;
        double normalized = value == 0d ? 0d : value; long bits = Double.isNaN(normalized) ? 0x7ff8000000000000L : Double.doubleToRawLongBits(normalized); out.writeLong(bits);
    }
    private static String string(Object value) { if (value == null) return null; if (value instanceof byte[] bytes) return new String(bytes, StandardCharsets.UTF_8); if (value instanceof java.nio.ByteBuffer buffer) { var copy=buffer.asReadOnlyBuffer(); byte[] bytes=new byte[copy.remaining()]; copy.get(bytes); return new String(bytes,StandardCharsets.UTF_8); } return value.toString(); }
    private static byte[] utf8(Object value) { String text=string(value); return text == null ? new byte[0] : text.getBytes(StandardCharsets.UTF_8); }
    private static void updateLong(MessageDigest digest, long value) { digest.update(new byte[] {(byte)(value >>> 56),(byte)(value >>> 48),(byte)(value >>> 40),(byte)(value >>> 32),(byte)(value >>> 24),(byte)(value >>> 16),(byte)(value >>> 8),(byte)value}); }
}
