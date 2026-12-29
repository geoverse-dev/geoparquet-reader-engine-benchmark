package dev.geoverse.bench;

import io.tileverse.parquetry.data.ReadOptions;
import io.tileverse.parquetry.dataset.ParquetSource;
import io.tileverse.parquetry.filter.Predicate;
import io.tileverse.parquetry.filter.Projection;
import io.tileverse.parquetry.filter.Value;
import io.tileverse.parquetry.io.ByteRangeSource;
import io.tileverse.parquetry.record.ParquetRecord;
import io.tileverse.parquetry.schema.ColumnPath;
import io.tileverse.storage.BatchReadResult;
import io.tileverse.storage.RangeReader;
import io.tileverse.storage.RangeRequest;
import io.tileverse.storage.cache.CachingRangeReader;
import io.tileverse.storage.cache.BypassStats;
import io.tileverse.storage.file.FileStorageProvider;
import io.tileverse.cache.CacheBudgets;
import io.tileverse.cache.CacheStats;
import io.tileverse.cache.CaffeineCacheManager;
import java.net.URI;
import java.nio.ByteBuffer;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.OptionalLong;
import java.util.concurrent.atomic.AtomicLong;
import java.util.stream.Stream;

/** Public HTTP/local fixture OSM benchmark using Parquetry physical predicates. */
public final class OsmParquetryBench {
    private static final ColumnPath TYPE=ColumnPath.of("osm_type"), ID=ColumnPath.of("osm_id"), TAGS=ColumnPath.of("tags"), GEOMETRY=ColumnPath.of("geometry");
    private static final ColumnPath XMIN=ColumnPath.of("bbox","xmin"), YMIN=ColumnPath.of("bbox","ymin"), XMAX=ColumnPath.of("bbox","xmax"), YMAX=ColumnPath.of("bbox","ymax");
    private static final String PREDICATE="bbox.xmin <= maxx AND bbox.xmax >= minx AND bbox.ymin <= maxy AND bbox.ymax >= miny + finite/non-inverted residual";
    private static final class Counting implements RangeReader {
        final RangeReader delegate;
        final AtomicLong singleCalls=new AtomicLong(),batchCalls=new AtomicLong(),logicalRanges=new AtomicLong(),requestedBytes=new AtomicLong();
        Counting(RangeReader d){delegate=d;}
        @Override public ByteBuffer readRange(long o,int l){accountSingle(l);return delegate.readRange(o,l);}
        @Override public int readRange(long o,int l,ByteBuffer t){accountSingle(l);return delegate.readRange(o,l,t);}
        @Override public BatchReadResult readRanges(List<RangeRequest> requests){
            RangeRequest.validate(requests);
            batchCalls.incrementAndGet();
            long ranges=0,bytes=0;
            for(RangeRequest request:requests){ranges++;bytes+=request.range().length();}
            logicalRanges.addAndGet(ranges);
            requestedBytes.addAndGet(bytes);
            return delegate.readRanges(requests);
        }
        private void accountSingle(int length){singleCalls.incrementAndGet();logicalRanges.incrementAndGet();requestedBytes.addAndGet(Math.max(0,length));}
        @Override public OptionalLong size(){return delegate.size();}
        @Override public String getSourceIdentifier(){return delegate.getSourceIdentifier();}
        @Override public Optional<String> version(){return delegate.version();}
        @Override public void close()throws java.io.IOException{delegate.close();}
        void reset(){singleCalls.set(0);batchCalls.set(0);logicalRanges.set(0);requestedBytes.set(0);}
    }
    record Window(String name,double minx,double miny,double maxx,double maxy,String theme){}
    public static void main(String[] args)throws Exception{
        if(args.length<6||args.length>14)throw new IllegalArgumentException("URL WORKLOAD OPERATION REPEATS WARMUPS CACHE_MODE [MAX_BYTES CACHE_BYTES CACHE_MAX_READ_BYTES [TRANSPORT [COALESCE_GAP_BYTES COALESCE_MAX_BYTES PARALLELISM] [QUERY_TIMEOUT_SECONDS]]]");
        String source=args[0],operation=args[2],cache=args[5];int repeats=Integer.parseInt(args[3]),warmups=Integer.parseInt(args[4]);
        long budget=args.length>=7?Long.parseLong(args[6]):Long.MAX_VALUE;
        long cacheBytes=args.length>=8?Long.parseLong(args[7]):2L<<30;
        long maxReadBytes=args.length>=9?Long.parseLong(args[8]):512L<<20;
        String transportSpec=args.length>=10?args[9]:"single-sequential";
        Integer gapOverride=args.length>=11?Integer.valueOf(args[10]):null;
        Integer maxOverride=args.length>=12?Integer.valueOf(args[11]):null;
        Integer parallelOverride=args.length>=13?Integer.valueOf(args[12]):null;
        double queryTimeoutSeconds=args.length>=14?Double.parseDouble(args[13]):0.0;
        OsmTransportProfile transportProfile=OsmTransportProfile.parse(transportSpec,gapOverride,maxOverride,parallelOverride);
        if(!List.of("ids","geometry","tags","features","thematic").contains(operation))throw new IllegalArgumentException("unsupported operation");
        URI uri=source.startsWith("http")?URI.create(source):null;
        OsmHttpRangeReader transport=uri==null?null:new OsmHttpRangeReader(uri,Duration.ofSeconds(60),budget,transportProfile);
        RangeReader raw=uri==null?FileStorageProvider.openRangeReader(Path.of(source).toAbsolutePath()):transport;
        Counting physical=new Counting(raw);CachingRangeReader cached=null;if(cache.equals("on")){var manager=new CaffeineCacheManager(new CacheBudgets(cacheBytes,64L<<20));cached=CachingRangeReader.builder(physical).cacheManager(manager).maxReadSize(maxReadBytes).build();}final RangeReader effective=cached==null?physical:cached;
        List<Window>windows=readWorkload(Path.of(args[1]));
        try(effective;ByteRangeSource bytes=ByteRangeSource.of(effective)){
            ParquetSource dataset=ParquetSource.open(bytes);
            final CachingRangeReader queryCache=cached;
            final OsmServerAccounting meter=OsmServerAccounting.fromEnvironment();
            for(int repetition=-warmups;repetition<repeats;repetition++)for(Window window:windows){final Window current=window;Result result=withTimeout(queryTimeoutSeconds,()->query(dataset,current,operation,physical,queryCache,transport,meter));if(repetition>=0)emit(window,repetition,operation,result,physical,transport,transportProfile);}
        }
    }
    record Result(long rows,String ids,String content,double readMs,double validationMs,double totalMs,String projection,long cacheHits,long cacheMisses,long bypassCalls,long bypassBytes,OsmServerAccounting.Accounting server){}
    @FunctionalInterface interface QueryCall<T>{T call()throws Exception;}
    private static final java.util.concurrent.ScheduledExecutorService TIMEOUTS=java.util.concurrent.Executors.newSingleThreadScheduledExecutor(r->{Thread t=new Thread(r,"osm-query-timeout");t.setDaemon(true);return t;});
    static <T>T withTimeout(double seconds,QueryCall<T> action)throws Exception{if(seconds<=0)return action.call();long millis=Math.max(1,Math.round(seconds*1000.0));var deadline=TIMEOUTS.schedule(()->{System.err.printf(Locale.ROOT,"query timeout after %.3fs%n",seconds);System.err.flush();Runtime.getRuntime().halt(124);},millis,java.util.concurrent.TimeUnit.MILLISECONDS);try{return action.call();}finally{deadline.cancel(false);}}
    static Result query(ParquetSource dataset,Window w,String operation,Counting physical,CachingRangeReader cached,OsmHttpRangeReader transport,OsmServerAccounting meter)throws Exception{
        List<ColumnPath> columns=new ArrayList<>(List.of(TYPE,ID,XMIN,YMIN,XMAX,YMAX));boolean content=!operation.equals("ids");boolean themed=w.theme!=null&&!w.theme.isEmpty();
        if(operation.equals("geometry")||operation.equals("features")||operation.equals("thematic"))columns.add(GEOMETRY);if(themed||operation.equals("tags")||operation.equals("features")||operation.equals("thematic"))columns.add(TAGS);
        Projection projection=Projection.ofPhysical(columns);Predicate predicate=new Predicate.And(List.of(new Predicate.LtEq(XMIN,new Value.DoubleVal(w.maxx)),new Predicate.GtEq(XMAX,new Value.DoubleVal(w.minx)),new Predicate.LtEq(YMIN,new Value.DoubleVal(w.maxy)),new Predicate.GtEq(YMAX,new Value.DoubleVal(w.miny))));
        physical.reset();if(transport!=null)transport.reset();
        CacheStats beforeCache=cached==null?null:cached.getCacheStats();BypassStats beforeBypass=cached==null?null:cached.getBypassStats();long serverMark=meter==null?0L:meter.mark();long started=System.nanoTime();long count=0;OsmCanonical canonical=new OsmCanonical();
        try(Stream<ParquetRecord> stream=dataset.read(predicate,projection,ReadOptions.DEFAULTS)){for(var iterator=stream.iterator();iterator.hasNext();){ParquetRecord r=iterator.next();Double xmin=value(r,XMIN),ymin=value(r,YMIN),xmax=value(r,XMAX),ymax=value(r,YMAX);Map<String,String>tags=columns.contains(TAGS)&&!r.isNull(TAGS)?normalize(r.readMap(TAGS)):null;if(!valid(xmin,ymin,xmax,ymax)||!theme(tags,w.theme))continue;String type=r.isNull(TYPE)?null:r.getString(TYPE);Long id=r.isNull(ID)?null:r.getLong(ID);byte[] geometry=columns.contains(GEOMETRY)&&!r.isNull(GEOMETRY)?r.getBinary(GEOMETRY):null;canonical.add(type,id,geometry,xmin,ymin,xmax,ymax,tags,content);count++;}}
        double readMs=(System.nanoTime()-started)/1e6;long validation=System.nanoTime();String ids=canonical.identityHash(),hash=content?canonical.contentHash():"";double validationMs=(System.nanoTime()-validation)/1e6;
        double totalMs=(System.nanoTime()-started)/1e6;
        CacheStats afterCache=cached==null?null:cached.getCacheStats();BypassStats afterBypass=cached==null?null:cached.getBypassStats();
        OsmServerAccounting.Accounting server=meter==null?null:meter.accounting(serverMark);
        return new Result(count,ids,hash,readMs,validationMs,totalMs,String.join(",",columns.stream().map(ColumnPath::toString).toList()),cached==null?0:afterCache.hitCount()-beforeCache.hitCount(),cached==null?0:afterCache.missCount()-beforeCache.missCount(),cached==null?0:afterBypass.calls()-beforeBypass.calls(),cached==null?0:afterBypass.bytes()-beforeBypass.bytes(),server);
    }
    static Double value(ParquetRecord r,ColumnPath p){return r.isNull(p)?null:r.getDouble(p);} static boolean valid(Double a,Double b,Double c,Double d){return a!=null&&b!=null&&c!=null&&d!=null&&Double.isFinite(a)&&Double.isFinite(b)&&Double.isFinite(c)&&Double.isFinite(d)&&a<=c&&b<=d;}
    static Map<String,String>normalize(Map<?,?>input){Map<String,String>out=new java.util.LinkedHashMap<>();for(var entry:input.entrySet())out.put(text(entry.getKey()),text(entry.getValue()));return out;} static String text(Object value){if(value==null)return null;if(value instanceof byte[] bytes)return new String(bytes,java.nio.charset.StandardCharsets.UTF_8);if(value instanceof ByteBuffer buffer){ByteBuffer copy=buffer.asReadOnlyBuffer();byte[]bytes=new byte[copy.remaining()];copy.get(bytes);return new String(bytes,java.nio.charset.StandardCharsets.UTF_8);}if(value instanceof java.lang.foreign.MemorySegment segment)return new String(segment.toArray(java.lang.foreign.ValueLayout.JAVA_BYTE),java.nio.charset.StandardCharsets.UTF_8);return value.toString();}
    static boolean theme(Map<String,String>tags,String theme){if(theme==null||theme.isEmpty())return true;if(tags==null)return false;return switch(theme){case"secondary_roads"->"secondary".equals(tags.get("highway"));case"primary_roads"->"primary".equals(tags.get("highway"));case"buildings"->tags.containsKey("building");case"schools"->"school".equals(tags.get("amenity"));case"hospitals"->"hospital".equals(tags.get("amenity"));case"railways"->tags.containsKey("railway");case"forests"->"forest".equals(tags.get("landuse"))||"wood".equals(tags.get("natural"));case"administrative_boundaries"->"administrative".equals(tags.get("boundary"));default->throw new IllegalArgumentException("unknown theme "+theme);};}
    static List<Window> readWorkload(Path path)throws Exception{List<String>lines=java.nio.file.Files.readAllLines(path);List<Window>result=new ArrayList<>();for(int i=1;i<lines.size();i++){String[]p=lines.get(i).split(",",-1);result.add(new Window(p[0],Double.parseDouble(p[1]),Double.parseDouble(p[2]),Double.parseDouble(p[3]),Double.parseDouble(p[4]),p.length>8?p[8]:""));}return result;}
    static void emit(Window w,int repetition,String operation,Result r,Counting physical,OsmHttpRangeReader transport,OsmTransportProfile profile){
        System.out.printf(Locale.ROOT,"%s,%d,%s,%s,%.12g,%.12g,%.12g,%.12g,%d,%s,%s,%.6f,%.6f,%.6f,\"%s\",\"%s\",%d,%d,%d,%d,%d,%d,%s,%d,%d,%d,%d,%d,%d,%d,%d,%d%s%n",
            w.name,repetition,operation,w.theme,w.minx,w.miny,w.maxx,w.maxy,r.rows,r.ids,r.content,r.readMs,r.validationMs,r.totalMs,r.projection,PREDICATE,
            transport==null?0:transport.httpRequests(),transport==null?0:transport.wireBytes(),r.cacheHits,r.cacheMisses,r.bypassCalls,r.bypassBytes,
            profile.name(),profile.gapBytes(),profile.maxBytes(),profile.parallelism(),
            physical.singleCalls.get(),physical.batchCalls.get(),physical.logicalRanges.get(),physical.requestedBytes.get(),
            transport==null?0:transport.coalescedRequests(),transport==null?0:transport.overfetchBytes(),OsmServerAccounting.csvSuffix(r.server()));
        System.out.flush();
    }
}
