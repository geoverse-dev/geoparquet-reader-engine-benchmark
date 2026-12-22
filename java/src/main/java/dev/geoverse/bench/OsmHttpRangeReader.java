package dev.geoverse.bench;

import io.tileverse.storage.RangeReader;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.ByteBuffer;
import java.time.Duration;
import java.util.OptionalLong;
import java.util.concurrent.atomic.AtomicLong;

/** Conditional, bounded HTTP RangeReader; never accepts a full-object response. */
final class OsmHttpRangeReader implements RangeReader {
    private final URI uri; private final HttpClient client; private final Duration timeout; private final long size; private final String etag; private final long budget;
    private final AtomicLong calls = new AtomicLong(), bytes = new AtomicLong();
    OsmHttpRangeReader(URI uri, Duration timeout, long budget) {
        this.uri=uri; this.timeout=timeout; this.budget=budget; this.client=HttpClient.newBuilder().connectTimeout(timeout).followRedirects(HttpClient.Redirect.NORMAL).build();
        HttpResponse<Void> response=send(base().method("HEAD",HttpRequest.BodyPublishers.noBody()).build(),HttpResponse.BodyHandlers.discarding());
        if(response.statusCode()/100!=2) throw new IllegalStateException("HEAD returned HTTP "+response.statusCode());
        this.size=response.headers().firstValueAsLong("Content-Length").orElseThrow(()->new IllegalStateException("missing Content-Length"));
        this.etag=response.headers().firstValue("ETag").filter(value->!value.startsWith("W/")).orElse(null);
    }
    @Override public ByteBuffer readRange(long offset,int length){ByteBuffer target=ByteBuffer.allocate(length);readRange(offset,length,target);target.flip();return target;}
    @Override public int readRange(long offset,int length,ByteBuffer target){
        if(offset<0||length<0||offset+length>size) throw new IllegalArgumentException("range outside object");
        if(bytes.get()+length>budget) throw new IllegalStateException("transfer budget exceeded");
        long end=offset+length-1; HttpRequest.Builder builder=base().header("Range","bytes="+offset+"-"+end); if(etag!=null)builder.header("If-Match",etag);
        HttpResponse<java.io.InputStream> response=send(builder.GET().build(),HttpResponse.BodyHandlers.ofInputStream()); calls.incrementAndGet();
        if(response.statusCode()==412){try{response.body().close();}catch(IOException ignored){}throw new IllegalStateException("snapshot changed (HTTP 412)");} if(response.statusCode()!=206){try{response.body().close();}catch(IOException ignored){}throw new IllegalStateException("Range returned HTTP "+response.statusCode());}
        String expected="bytes "+offset+"-"+end+"/"+size; if(!expected.equals(response.headers().firstValue("Content-Range").orElse("")))throw new IllegalStateException("invalid Content-Range");
        byte[] body;try(var stream=response.body()){body=stream.readNBytes(length+1);}catch(IOException e){throw new UncheckedIOException(e);} if(body.length!=length)throw new IllegalStateException("truncated/oversized Range body"); target.put(body); bytes.addAndGet(body.length); return body.length;
    }
    @Override public OptionalLong size(){return OptionalLong.of(size);} @Override public String getSourceIdentifier(){return uri.toString();} @Override public void close() throws IOException {}
    long calls(){return calls.get();} long bytes(){return bytes.get();} void reset(){calls.set(0);bytes.set(0);}
    private HttpRequest.Builder base(){return HttpRequest.newBuilder(uri).timeout(timeout).header("Accept-Encoding","identity").header("User-Agent","geoverse-geoparquet-reader-benchmark/1.0");}
    private <T> HttpResponse<T> send(HttpRequest request,HttpResponse.BodyHandler<T> handler){try{return client.send(request,handler);}catch(InterruptedException e){Thread.currentThread().interrupt();throw new IllegalStateException(e);}catch(IOException e){throw new UncheckedIOException(e);}}
}
