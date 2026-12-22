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
    private final List<byte[]> identities = new ArrayList<>(); private final List<byte[]> contents = new ArrayList<>();
    void add(String type, Long id, byte[] geometry, Double xmin, Double ymin, Double xmax, Double ymax, Map<?, ?> tags, boolean content) {
        try {
            var ib = new ByteArrayOutputStream(); var identity = new DataOutputStream(ib); text(identity, type); if (id == null) identity.writeByte(0); else { identity.writeByte(1); identity.writeLong(id); } identities.add(ib.toByteArray()); if (!content) return;
            var rb = new ByteArrayOutputStream(); var row = new DataOutputStream(rb); row.write("OSM1".getBytes(StandardCharsets.US_ASCII)); row.write(ib.toByteArray()); nullable(row, geometry);
            boolean bboxNull = xmin == null && ymin == null && xmax == null && ymax == null; row.writeByte(bboxNull ? 0 : 1); if (!bboxNull) { number(row,xmin); number(row,ymin); number(row,xmax); number(row,ymax); }
            if (tags == null) row.writeByte(0); else { row.writeByte(1); row.writeLong(tags.size()); List<Map.Entry<?,?>> entries = new ArrayList<>(tags.entrySet()); entries.sort((a,b)->Arrays.compareUnsigned(utf8(a.getKey()),utf8(b.getKey()))); byte[] previous=null; for (var e:entries) { byte[] key=utf8(e.getKey()); if(previous!=null&&Arrays.equals(previous,key)) throw new IllegalArgumentException("duplicate tag key"); text(row,string(e.getKey())); text(row,string(e.getValue())); previous=key; } }
            contents.add(rb.toByteArray());
        } catch (java.io.IOException impossible) { throw new AssertionError(impossible); }
    }
    String identityHash(){return hash(identities);} String contentHash(){return contents.isEmpty()?"":hash(contents);}
    private static String hash(List<byte[]> values){try{var d=MessageDigest.getInstance("SHA-256");values.sort(Arrays::compareUnsigned);for(byte[] v:values){updateLong(d,v.length);d.update(v);}return HexFormat.of().formatHex(d.digest());}catch(java.security.NoSuchAlgorithmException e){throw new AssertionError(e);}}
    private static void text(DataOutputStream out,String value)throws java.io.IOException{nullable(out,value==null?null:value.getBytes(StandardCharsets.UTF_8));}
    private static void nullable(DataOutputStream out,byte[] value)throws java.io.IOException{out.writeByte(value==null?0:1);if(value!=null){out.writeLong(value.length);out.write(value);}}
    private static void number(DataOutputStream out,Double value)throws java.io.IOException{out.writeByte(value==null?0:1);if(value!=null){double n=value==0d?0d:value;out.writeLong(Double.isNaN(n)?0x7ff8000000000000L:Double.doubleToRawLongBits(n));}}
    private static String string(Object value){if(value==null)return null;if(value instanceof byte[] bytes)return new String(bytes,StandardCharsets.UTF_8);if(value instanceof java.nio.ByteBuffer buffer){var copy=buffer.asReadOnlyBuffer();byte[] bytes=new byte[copy.remaining()];copy.get(bytes);return new String(bytes,StandardCharsets.UTF_8);}return value.toString();}
    private static byte[] utf8(Object value){String text=string(value);return text==null?new byte[0]:text.getBytes(StandardCharsets.UTF_8);}
    private static void updateLong(MessageDigest d,long v){d.update(new byte[]{(byte)(v>>>56),(byte)(v>>>48),(byte)(v>>>40),(byte)(v>>>32),(byte)(v>>>24),(byte)(v>>>16),(byte)(v>>>8),(byte)v});}
}
