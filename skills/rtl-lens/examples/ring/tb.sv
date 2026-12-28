`timescale 1ns/1ps
module pair_tb #(parameter bit FAULT = 0);
    reg clk, rst_n, wr, permit;
    reg [31:0] din;
    reg [1:0] want;
    wire [63:0] out;
    wire [1:0] valid;
    wire u0, u1;
    demo_ring #(.FAULT(FAULT)) queue (
        .clock_i(clk), .reset_ni(rst_n), .kill_i(1'b0),
        .write_i(wr), .payload_i(din), .permit_i(permit), .want_i(want),
        .offer_o(valid), .items_o(out), .take_first_o(u0), .take_next_o(u1)
    );
    integer fd, ident, n, pos, stall, gap, aux, seed, lag, span;
    integer c, sent, got, count, age, req, armed, take;
    string input_name;
    function automatic [31:0] word_tag(input integer index);
        word_tag = {16'h5a3c, seed[7:0], index[7:0]};
    endfunction
    task automatic tick;
        begin
            #3 clk=1;
            #5 clk=0;
            c=c+1;
        end
    endtask

    // Sample pins before nonblocking updates at an executed edge.
    always @(posedge clk) begin
        if (rst_n)
            $display("EDGE,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0h,%08h,%08h",
                     $time,c,!permit,req,u0,u1,queue.head_q,valid,out[31:0],out[63:32]);
    end

    initial begin
        $dumpfile("run.vcd");
        $dumpvars(0, pair_tb);
        if (!$value$plusargs("INPUT=%s", input_name)) $fatal(1, "INPUT");
        fd = $fopen(input_name, "r");
        if (!fd || $fscanf(fd, "%d %d %d %d %d %d %d %d %d",
            ident,n,pos,stall,gap,aux,seed,lag,span)!=9) $fatal(1,"bad vector");
        $fclose(fd);
        if (stall!=1 || gap!=0 || span!=1 || lag!=0 || aux<0 || aux>1 ||
            n<2 || n>36 || pos<0 || pos+2>n) $fatal(1,"out of scope");
        clk=0; rst_n=0; wr=0; permit=0; want=0; din=0;
        c=0; age=-1; got=0; sent=0; armed=0;
        #2; tick(); #2; tick(); rst_n=1;
        while(c < 128) begin
            count=sent-got;
            if(age<0 && got==pos && count>0) age=0;
            if(age==aux) armed=1;
            permit=(age!=0);
            wr=(sent<n && count<5);
            din=word_tag(sent);
            req=0;
            if(count>0 && (permit || armed)) req=(armed && count>=2)?2:1;
            want=(req==2)?2'b11:(req==1)?2'b01:2'b00;
            #2;
            take=u0+u1;
            $display("OBS,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d",
                     ident,c,age,!permit,armed,req,permit?req:0,got,got);
            $display("PRE,c=%0d,sent=%0d,got=%0d,age=%0d,pending=%0d,wr=%b,stall=%b,req=%0d,count=%0d,rptr=%0d,valid=%b,out0=%08h,out1=%08h,expect0=%08h,expect1=%08h",
                     c,sent,got,age,armed,wr,!permit,req,count,queue.head_q,valid,
                     out[31:0],out[63:32],word_tag(got),word_tag(got+1));
            if (take!==(permit?req:0) || valid!=={count>=2,count>=1})
                $fatal(1,"protocol mismatch");
            if ((count>0 && out[31:0]!==word_tag(got)) ||
                (count>1 && out[63:32]!==word_tag(got+1))) begin
                $display("CASE,%0d,%0d,FAIL_HEAD",ident,c);
                $finish;
            end
            tick();
            sent=sent+wr;
            got=got+take;
            if(take!=0) armed=0;
            if(age>=0) age=age+1;
            if(got==n && c==n+6) begin
                $display("CASE,%0d,%0d,PASS",ident,c);
                $finish;
            end
        end
        $fatal(1,"timeout");
    end
endmodule
