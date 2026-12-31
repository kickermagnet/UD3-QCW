package com.ud3.control;

import android.app.Activity;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothSocket;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.os.Build;
import android.os.Bundle;
import android.provider.Settings;
import android.view.KeyEvent;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.IOException;
import java.io.InputStream;
import java.util.UUID;
import java.util.concurrent.LinkedBlockingDeque;

/**
 * The whole user interface and the UD3 protocol are in assets/index.html. This class only moves bytes
 * between that page and a paired Bluetooth serial (SPP) module, and stops the coil when the app is left.
 */
public class MainActivity extends Activity {
    private static final UUID SPP = UUID.fromString("00001101-0000-1000-8000-00805F9B34FB");
    private static final String CONNECT_PERMISSION = "android.permission.BLUETOOTH_CONNECT";
    private static final String ESTOP = "\u001b";

    private WebView web;
    private volatile Connection connection;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        web = new WebView(this);
        web.setBackgroundColor(Color.rgb(20, 23, 28));
        web.getSettings().setJavaScriptEnabled(true);
        web.getSettings().setDomStorageEnabled(true);
        web.getSettings().setTextZoom(100);
        web.addJavascriptInterface(new Bridge(), "UD3");
        web.loadUrl("file:///android_asset/index.html");
        setContentView(web);
    }

    /** Leaving the app, a call coming in, screen off: nobody is watching the stop button any more. */
    @Override
    protected void onPause() {
        Connection c = connection;
        if (c != null) c.estop();
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        Connection c = connection;
        if (c != null) c.close();
        super.onDestroy();
    }

    /** Both volume keys are an emergency stop that can be found without looking. */
    @Override
    public boolean dispatchKeyEvent(KeyEvent event) {
        int key = event.getKeyCode();
        Connection c = connection;
        if (c != null && (key == KeyEvent.KEYCODE_VOLUME_DOWN || key == KeyEvent.KEYCODE_VOLUME_UP)) {
            if (event.getAction() == KeyEvent.ACTION_DOWN && event.getRepeatCount() == 0) {
                c.estop();
                toPage("estop", "");
            }
            return true;
        }
        return super.dispatchKeyEvent(event);
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] permissions, int[] results) {
        toPage("permission", hasPermission() ? "yes" : "no");
    }

    private boolean hasPermission() {
        return Build.VERSION.SDK_INT < 31
                || checkSelfPermission(CONNECT_PERMISSION) == PackageManager.PERMISSION_GRANTED;
    }

    private void toPage(final String type, final String data) {
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                web.evaluateJavascript("ud3Bt(" + JSONObject.quote(type) + "," + JSONObject.quote(data) + ")", null);
            }
        });
    }

    /** Called from the page, on a WebView thread. */
    public class Bridge {
        /** {"state": "ok" | "permission" | "off" | "none", "devices": [{"name", "address"}]} */
        @JavascriptInterface
        public String devices() {
            JSONObject out = new JSONObject();
            JSONArray list = new JSONArray();
            try {
                BluetoothAdapter adapter = BluetoothAdapter.getDefaultAdapter();
                String state = "ok";
                if (adapter == null) state = "none";
                else if (!hasPermission()) state = "permission";
                else if (!adapter.isEnabled()) state = "off";
                else {
                    for (BluetoothDevice d : adapter.getBondedDevices()) {
                        JSONObject o = new JSONObject();
                        o.put("name", d.getName() == null ? d.getAddress() : d.getName());
                        o.put("address", d.getAddress());
                        list.put(o);
                    }
                }
                out.put("state", state);
                out.put("devices", list);
            } catch (Exception e) {
                return "{\"state\":\"permission\",\"devices\":[]}";
            }
            return out.toString();
        }

        @JavascriptInterface
        public void askPermission() {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    if (Build.VERSION.SDK_INT >= 31) requestPermissions(new String[]{CONNECT_PERMISSION}, 1);
                }
            });
        }

        @JavascriptInterface
        public void openBluetoothSettings() {
            startActivity(new Intent(Settings.ACTION_BLUETOOTH_SETTINGS));
        }

        @JavascriptInterface
        public void connect(String address) {
            Connection old = connection;
            if (old != null) old.close();
            connection = new Connection(address);
            connection.start();
        }

        @JavascriptInterface
        public void send(String text) {
            Connection c = connection;
            if (c != null) c.out.addLast(text);
        }

        @JavascriptInterface
        public void estop() {
            Connection c = connection;
            if (c != null) c.estop();
        }

        @JavascriptInterface
        public void close() {
            Connection c = connection;
            if (c != null) c.close();
        }
    }

    /** One Bluetooth connection: this thread connects and reads, a second one writes. */
    private class Connection extends Thread {
        final LinkedBlockingDeque<String> out = new LinkedBlockingDeque<String>();
        private final String address;
        private volatile BluetoothSocket socket;
        private volatile boolean closing;

        Connection(String address) {
            this.address = address;
        }

        /** Anything still waiting to be sent is dropped, so nothing can follow the stop. */
        void estop() {
            out.clear();
            out.addFirst(ESTOP);
        }

        /** Lets the writer send what is left (the page ends with a stop), then closes the socket. */
        void close() {
            closing = true;
            if (socket == null || !socket.isConnected()) closeSocket();
        }

        private void closeSocket() {
            BluetoothSocket s = socket;
            if (s != null) {
                try {
                    s.close();
                } catch (IOException ignored) {
                }
            }
        }

        @Override
        public void run() {
            String reason = "";
            try {
                BluetoothDevice device = BluetoothAdapter.getDefaultAdapter().getRemoteDevice(address);
                socket = device.createRfcommSocketToServiceRecord(SPP);
                socket.connect();
                if (closing) throw new IOException("closed");
                new Writer().start();
                toPage("open", "");
                InputStream in = socket.getInputStream();
                byte[] buffer = new byte[4096];
                int n;
                while ((n = in.read(buffer)) > 0) {
                    toPage("data", new String(buffer, 0, n, "ISO-8859-1"));
                }
            } catch (IOException e) {
                reason = String.valueOf(e.getMessage());
            } catch (SecurityException e) {
                reason = "Bluetooth permission is missing";
            } catch (RuntimeException e) {
                reason = String.valueOf(e.getMessage());
            }
            boolean asked = closing;
            closing = true;
            closeSocket();
            if (connection == this) {
                connection = null;
                toPage("closed", asked ? "" : reason);
            }
        }

        private class Writer extends Thread {
            @Override
            public void run() {
                try {
                    while (true) {
                        String text = out.poll(100, java.util.concurrent.TimeUnit.MILLISECONDS);
                        if (text != null) {
                            socket.getOutputStream().write(text.getBytes("ISO-8859-1"));
                        } else if (closing) {
                            break;
                        }
                    }
                } catch (IOException ignored) {
                } catch (InterruptedException ignored) {
                }
                closeSocket();      // ends the read loop, which reports it
            }
        }
    }
}
