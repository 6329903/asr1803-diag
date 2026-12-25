package com.asr1803.diag;

import java.util.Map;

/**
 * Optional connectivity probe used by the self-check engine.
 *
 * <p>The returned map is {@code {ok:boolean, ms:int, reason:String}}; the
 * engine never lets a probe turn the overall result into {@code fail}.
 */
@FunctionalInterface
public interface Probe {
    Map<String, Object> run();
}
