`timescale 1ns/1ps
module tb;
    logic clk = 0, rst_n = 0, issue = 0, finish = 0;
    logic [1:0] current = 0, saved = 0;
    wire [1:0] chosen;
    wire [3:0] busy;
    slots dut(.*);

    always #5 clk = ~clk;
    always @(posedge clk)
        if (rst_n && issue)
            $display("ns=%0d ISSUE chosen=%0d busy=0x%h finish=%0d saved=%0d current=%0d",
                     $time, chosen, busy, finish, saved, current);

    initial begin
        $dumpfile("slots.vcd");
        $dumpvars(0, tb);
        @(negedge clk);
        rst_n = 1;
        issue = 1;                  // Acquire station 0.
        @(negedge clk);             // Acquire station 1.
        @(negedge clk);
        finish = 1;                 // Legal reuse of station 0.
        @(negedge clk);
        current = 0;
        saved = 1;                  // Finish 1 while the current pointer is 0.
        @(negedge clk);
        $finish;
    end
endmodule
