// An alarm flag and the first recorded reason for the same incident.
module thermal_alarm (
    input  logic       clk,
    input  logic       clear,
    input  logic       sample_valid,
    input  logic       crc_bad,
    input  logic [9:0] temperature,
    output logic       alarm,
    output logic [3:0] alarm_code
);
    localparam logic [3:0] ERR_FRAME = 4'h2,
                           ERR_HOT   = 4'h5;

    wire format_fault = sample_valid && crc_bad;
    wire high_fault = sample_valid && (temperature > 10'd800);

    // A bad frame has priority when both predicates are true.
    always_ff @(posedge clk) begin
        if (clear)
            alarm_code <= '0;
        else if (alarm_code == 0) begin
            if (format_fault)
                alarm_code <= ERR_FRAME;
            else if (high_fault)
                alarm_code <= ERR_HOT;
        end
    end

    assign alarm = |alarm_code;
endmodule
