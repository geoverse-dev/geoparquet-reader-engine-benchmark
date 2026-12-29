package dev.geoverse.bench;

import static org.apache.parquet.filter2.predicate.FilterApi.and;
import static org.apache.parquet.filter2.predicate.FilterApi.doubleColumn;
import static org.apache.parquet.filter2.predicate.FilterApi.gtEq;
import static org.apache.parquet.filter2.predicate.FilterApi.ltEq;

import java.net.URI;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import org.apache.parquet.example.data.Group;
import org.apache.parquet.filter2.compat.FilterCompat;
import org.apache.parquet.filter2.predicate.FilterPredicate;
import org.apache.parquet.hadoop.ParquetFileReader;
import org.apache.parquet.hadoop.ParquetReader;
import org.apache.parquet.hadoop.api.ReadSupport;
import org.apache.parquet.hadoop.example.GroupReadSupport;
import org.apache.parquet.io.InputFile;
import org.apache.parquet.io.LocalInputFile;
import org.apache.parquet.schema.MessageType;
import org.apache.parquet.schema.Type;

/** Public HTTP/local fixture OSM benchmark using Apache parquet-java. */
public final class OsmParquetJavaBench {
    private static final String PREDICATE="bbox.xmin <= maxx AND bbox.xmax >= minx AND bbox.ymin <= maxy AND bbox.ymax >= miny + finite/non-inverted residual";
    record Window(String name,double minx,double miny,double maxx,double maxy,String theme){} record Result(long rows,String ids,String content,double readMs,double validationMs,double totalMs,String projection,long httpRequests,long requestedBytes,long transferredBytes,OsmServerAccounting.Accounting server){}
    public static void main(String[] args)throws Exception{
        if(args.length<5||args.length>7)throw new IllegalArgumentException("URL WORKLOAD OPERATION REPEATS WARMUPS [MAX_BYTES [QUERY_TIMEOUT_SECONDS]]");String source=args[0],operation=args[2];int repeats=Integer.parseInt(args[3]),warmups=Integer.parseInt(args[4]);long budget=args.length>=6?Long.parseLong(args[5]):Long.MAX_VALUE;double queryTimeoutSeconds=args.length>=7?Double.parseDouble(args[6]):0.0;
        if(!List.of("ids","geometry","tags","features","thematic").contains(operation))throw new IllegalArgumentException("unsupported operation");
        HttpRangeInputFile http=source.startsWith("http")?new HttpRangeInputFile(URI.create(source),Duration.ofSeconds(60),budget):null;InputFile input=http!=null?http:new LocalInputFile(Path.of(source).toAbsolutePath());List<Window>windows=readWorkload(Path.of(args[1]));MessageType projection=projection(input,operation,windows.stream().anyMatch(w->w.theme!=null&&!w.theme.isEmpty()));
        OsmServerAccounting meter=OsmServerAccounting.fromEnvironment();
        for(int repetition=-warmups;repetition<repeats;repetition++)for(Window window:windows){Result result=withTimeout(queryTimeoutSeconds,()->query(input,projection,window,operation,http,meter));if(repetition>=0)emit(window,repetition,operation,result);}
    }
    @FunctionalInterface interface QueryCall<T>{T call()throws Exception;}
    private static final java.util.concurrent.ScheduledExecutorService TIMEOUTS=java.util.concurrent.Executors.newSingleThreadScheduledExecutor(r->{Thread t=new Thread(r,"osm-query-timeout");t.setDaemon(true);return t;});
    static <T>T withTimeout(double seconds,QueryCall<T> action)throws Exception{if(seconds<=0)return action.call();long millis=Math.max(1,Math.round(seconds*1000.0));var deadline=TIMEOUTS.schedule(()->{System.err.printf(Locale.ROOT,"query timeout after %.3fs%n",seconds);System.err.flush();Runtime.getRuntime().halt(124);},millis,java.util.concurrent.TimeUnit.MILLISECONDS);try{return action.call();}finally{deadline.cancel(false);}}
    static MessageType projection(InputFile input,String operation,boolean themed)throws Exception{
        MessageType full;try(ParquetFileReader reader=ParquetFileReader.open(input)){full=reader.getFileMetaData().getSchema();}
        Set<String>wanted=new HashSet<>(List.of("osm_type","osm_id","bbox"));if(List.of("geometry","features","thematic").contains(operation))wanted.add("geometry");if(themed||List.of("tags","features","thematic").contains(operation))wanted.add("tags");List<Type>fields=full.getFields().stream().filter(f->wanted.contains(f.getName())).toList();return new MessageType(full.getName(),fields);
    }
    static Result query(InputFile input,MessageType projection,Window w,String operation,HttpRangeInputFile http,OsmServerAccounting meter)throws Exception{
        if(http!=null)http.resetCounters();
        long serverMark=meter==null?0L:meter.mark();
        FilterPredicate predicate=and(and(ltEq(doubleColumn("bbox.xmin"),w.maxx),gtEq(doubleColumn("bbox.xmax"),w.minx)),and(ltEq(doubleColumn("bbox.ymin"),w.maxy),gtEq(doubleColumn("bbox.ymax"),w.miny)));
        ParquetReader.Builder<Group>builder=new ParquetReader.Builder<>(input){protected ReadSupport<Group>getReadSupport(){return new GroupReadSupport();}};long started=System.nanoTime(),count=0;boolean content=!operation.equals("ids");OsmCanonical canonical=new OsmCanonical();
        try(ParquetReader<Group>reader=builder.withFilter(FilterCompat.get(predicate)).set(ReadSupport.PARQUET_READ_SCHEMA,projection.toString()).build()){Group g;while((g=reader.read())!=null){Group bbox=group(g,"bbox");Double xmin=number(bbox,"xmin"),ymin=number(bbox,"ymin"),xmax=number(bbox,"xmax"),ymax=number(bbox,"ymax");Map<String,String>tags=map(g);if(!valid(xmin,ymin,xmax,ymax)||!theme(tags,w.theme))continue;String type=text(g,"osm_type");Long id=g.getFieldRepetitionCount("osm_id")==0?null:g.getLong("osm_id",0);byte[]geometry=g.getType().containsField("geometry")&&g.getFieldRepetitionCount("geometry")>0?g.getBinary("geometry",0).getBytes():null;canonical.add(type,id,geometry,xmin,ymin,xmax,ymax,tags,content);count++;}}
        double readMs=(System.nanoTime()-started)/1e6;long validation=System.nanoTime();String ids=canonical.identityHash(),hash=content?canonical.contentHash():"";double validationMs=(System.nanoTime()-validation)/1e6;double totalMs=(System.nanoTime()-started)/1e6;OsmServerAccounting.Accounting server=meter==null?null:meter.accounting(serverMark);return new Result(count,ids,hash,readMs,validationMs,totalMs,String.join(",",projection.getFields().stream().map(Type::getName).toList()),http==null?0:http.httpRequests(),http==null?0:http.requestedBytes(),http==null?0:http.transferredBytes(),server);
    }
    static Group group(Group g,String field){return g.getFieldRepetitionCount(field)==0?null:g.getGroup(field,0);} static Double number(Group g,String field){return g==null||g.getFieldRepetitionCount(field)==0?null:g.getDouble(field,0);} static String text(Group g,String field){return g.getFieldRepetitionCount(field)==0?null:g.getString(field,0);}
    static Map<String,String> map(Group g){if(g.getType().containsField("tags")&&g.getFieldRepetitionCount("tags")>0){Group tags=g.getGroup("tags",0);Map<String,String>out=new LinkedHashMap<>();for(int i=0;i<tags.getFieldRepetitionCount("key_value");i++){Group pair=tags.getGroup("key_value",i);String key=pair.getString("key",0),value=pair.getFieldRepetitionCount("value")==0?null:pair.getString("value",0);if(out.put(key,value)!=null)throw new IllegalArgumentException("duplicate tag key");}return out;}return null;}
    static boolean valid(Double a,Double b,Double c,Double d){return a!=null&&b!=null&&c!=null&&d!=null&&Double.isFinite(a)&&Double.isFinite(b)&&Double.isFinite(c)&&Double.isFinite(d)&&a<=c&&b<=d;}
    static boolean theme(Map<String,String>tags,String theme){if(theme==null||theme.isEmpty())return true;if(tags==null)return false;return switch(theme){case"secondary_roads"->"secondary".equals(tags.get("highway"));case"primary_roads"->"primary".equals(tags.get("highway"));case"buildings"->tags.containsKey("building");case"schools"->"school".equals(tags.get("amenity"));case"hospitals"->"hospital".equals(tags.get("amenity"));case"railways"->tags.containsKey("railway");case"forests"->"forest".equals(tags.get("landuse"))||"wood".equals(tags.get("natural"));case"administrative_boundaries"->"administrative".equals(tags.get("boundary"));default->throw new IllegalArgumentException("unknown theme "+theme);};}
    static List<Window>readWorkload(Path path)throws Exception{List<String>lines=Files.readAllLines(path);List<Window>result=new ArrayList<>();for(int i=1;i<lines.size();i++){String[]p=lines.get(i).split(",",-1);result.add(new Window(p[0],Double.parseDouble(p[1]),Double.parseDouble(p[2]),Double.parseDouble(p[3]),Double.parseDouble(p[4]),p.length>8?p[8]:""));}return result;}
    static void emit(Window w,int repetition,String operation,Result r){System.out.printf(Locale.ROOT,"%s,%d,%s,%s,%.12g,%.12g,%.12g,%.12g,%d,%s,%s,%.6f,%.6f,%.6f,\"%s\",\"%s\",%d,%d,,,,,%s,,,1,%d,,%d,%d,0,0%s%n",w.name,repetition,operation,w.theme,w.minx,w.miny,w.maxx,w.maxy,r.rows,r.ids,r.content,r.readMs,r.validationMs,r.totalMs,r.projection,PREDICATE,r.httpRequests,r.transferredBytes,"parquet-java-single-range",r.httpRequests,r.httpRequests,r.requestedBytes,OsmServerAccounting.csvSuffix(r.server()));System.out.flush();}
}
