`timescale 1ps/1ps
module capture (
    input  wire       clk,
    input  wire       rst_n,
    input  wire       en,
    input  wire [7:0] data,
    output reg  [7:0] q
);
    always @(posedge clk) begin
        if (!rst_n)
            q <= 8'h00;
        else if (en)
            q <= data;
    end
endmodule

module tb;
    reg clk, rst_n, en;
    reg [7:0] data;
    wire [7:0] q;

    capture dut (.clk(clk), .rst_n(rst_n), .en(en), .data(data), .q(q));

    initial begin
`ifdef RTL_LENS_FSDB
        $fsdbDumpfile("capture.fsdb");
        $fsdbDumpvars(0, tb);
`endif
        clk = 0;
        repeat (8) #5 clk = ~clk;
    end

    initial begin
        rst_n = 0;
        en = 0;
        data = 8'h00;
        #10 rst_n = 1;
        en = 1;
        data = 8'h25;
        #10 en = 0;
        data = 8'h7e;
        #10 en = 1;
        data = 8'hb4;
    end

    // Check after the NBA updates. No stimulus changes on a rising edge.
    initial begin
        #6  if (q !== 8'h00) $fatal(1, "reset");
        #10 if (q !== 8'h25) $fatal(1, "capture");
        #10 if (q !== 8'h25) $fatal(1, "hold");
        #10 if (q !== 8'hb4) $fatal(1, "resume");
        #5  $display("PASS capture, hold, resume");
        $finish;
    end
endmodule
