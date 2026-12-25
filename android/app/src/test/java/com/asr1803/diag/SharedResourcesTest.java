package com.asr1803.diag;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import org.junit.Test;

import java.io.InputStream;
import java.nio.charset.StandardCharsets;

import static org.junit.Assert.*;

public class SharedResourcesTest {
    @Test
    public void rulesJsonIsOnTestClasspath() throws Exception {
        try (InputStream in = getClass().getResourceAsStream("/rules.json")) {
            assertNotNull(in);
            String text = new String(in.readAllBytes(), StandardCharsets.UTF_8);
            JsonObject r = JsonParser.parseString(text).getAsJsonObject();
            assertEquals(-75, r.getAsJsonObject("thresholds").get("signal_pass_dbm").getAsInt());
        }
    }
}
